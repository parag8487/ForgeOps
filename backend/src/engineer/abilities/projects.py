# SPDX-License-Identifier: Apache-2.0
"""Projects, their environments, and the pages of ForgeOps."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final

from ...core.agent_presence import computer_in_use
from ...core.folders import holds_something, unfit
from ...core.project_source import APPROVAL, EMPTY, HERE, ProjectSource, project_source
from ...core.repository_names import repository_meant
from ...core.tenancy import tenant_clause, tenant_params
from ..doing import AGENT, NOTHING, PROJECT, Ability, Call, Cannot, Ctx, Now, Show, Spot, named
from ..website import BY_WORD, PARTS

_WHY: Final = "Asked for in the chat with the engineer"
_REPOSITORY: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+")


def _last(folder: str) -> str:
    """The name of a folder without the way to it."""
    return re.split(r"[\\/]", folder.rstrip("\\/"))[-1]


async def _open_page(ctx: Ctx) -> Now:
    page = ctx.arg("page").lower().strip("/")
    found = BY_WORD.get(page)
    if found is None:
        raise Cannot("no-such-page", f"There is no page '{ctx.arg('page')}'. There are: {', '.join(BY_WORD)}.")
    where = found.path
    if "{" in where and ctx.project_id is None:
        where = "/projects"
    elif where == "{run}":
        run = await ctx.one(
            "SELECT id FROM autonomous_deployments WHERE project_id = :p ORDER BY created_at DESC LIMIT 1",
            p=ctx.project,
        )
        where = f"{ctx.path}/autonomous-deploy/{run.id}" if run else f"{ctx.path}/deploy"
    path = where.replace("{project}", ctx.path if ctx.project_id else "").replace("{id}", str(ctx.project_id))
    if page == "project" and ctx.project_id is not None and (part := ctx.arg("part").lower()) in PARTS:
        path = ctx.part(part)
    return Now("done", "Here it is.", Show(path), link=(path, "Open it"))


async def _use_project(ctx: Ctx) -> Now:
    wanted, chosen = ctx.arg("project"), ctx.word("project")
    rows = await ctx.rows(
        "SELECT id, name, path FROM projects WHERE archived_at IS NULL AND "  # noqa: S608
        f"{tenant_clause(ctx.tenant_id)} ORDER BY created_at DESC",
        **tenant_params(ctx.tenant_id),
    )
    project = next((row for row in rows if f"p-{row.id}" == chosen), None)
    if project is None and wanted:
        exact = [row for row in rows if wanted.lower() in {row.name.lower(), str(row.id)}]
        # Two of the same name: the one that is open, or else the newest.
        project = next((row for row in exact if row.id == ctx.project_id), exact[0] if exact else None)
    if project is None:
        meant = repository_meant(wanted, [f"/{name}" for name in dict.fromkeys(row.name for row in rows)])
        fits = [name.removeprefix("/") for name in meant.possible]
        if meant.one:
            project = next(row for row in rows if f"/{row.name}" == meant.one)
        else:
            offered = sorted(rows, key=lambda row: row.name not in fits)[: len(fits) or 5]
            several = [row.name for row in offered]
            choices = tuple(
                (f"p-{row.id}", f"{row.name} ({row.path})" if several.count(row.name) > 1 else row.name)
                for row in offered
            )
            say = (
                f"More than one of your projects could be '{wanted}'. Which one is it?"
                if fits
                else f"You have no project called '{wanted}' in ForgeOps. Shall I take one of these, or look on your GitHub?"
                if wanted
                else "Which project do you mean?"
            )
            return Now("ask", say, choices=(*choices, ("github", "Look on my GitHub"), ("stop", "Stop")), key="project")
    ctx.kept["project"] = str(project.id)
    return Now("done", f"We are working on {project.name} now.", Show(f"/projects/{project.id}"))


def same_folder(one: str, other: str) -> bool:
    return one.replace("\\", "/").rstrip("/").casefold() == other.replace("\\", "/").rstrip("/").casefold()


async def _add_project(ctx: Ctx) -> Now:
    repository, folder, name = ctx.arg("repository"), ctx.arg("folder").rstrip("\\/ "), ctx.arg("name")
    repository = re.sub(r"^https?://github\.com/|\.git$|/$", "", repository)
    asks_github = bool(repository or ctx.kept.get("repositories"))
    if folder and not ctx.kept.get("project_id") and (why := unfit(folder, only_around_it=asks_github)):
        return Now("ask", f"{why} Which folder shall I take?", choices=(("stop", "Stop"),), key="folder")
    if (missing := ctx.kept.get("missing_folder")) and not ctx.kept.get("project_id"):
        answer, alike = ctx.word("folder"), [str(one) for one in missing.get("alike") or []]
        if not answer:
            say = f"There is no folder {missing['path']} on your computer. " + (
                "Did you mean this one?"
                if len(alike) == 1
                else "Which one do you mean?"
                if alike
                else "Which one shall I take?"
            )
            make = (("make", "Make this folder"),) if asks_github else ()
            near = tuple((f"f{n}", path) for n, path in enumerate(alike))
            return Now("ask", say, choices=(*near, *make, ("stop", "Stop")), key="folder")
        folder = alike[int(answer[1:])] if re.fullmatch(r"f\d+", answer) else str(missing["path"])
    if several := ctx.kept.get("repositories"):
        chosen = ctx.word("repository")
        if not chosen:
            first = str(ctx.kept.get("why") or "") or (
                "More than one repository could be meant, or I am not certain. Which one is it?"
                if ctx.kept.get("some_fit")
                else f"None of your repositories on GitHub is called '{repository}'. Which one do you mean?"
                if repository
                else "Your project is on GitHub, and I do not know which repository it is. Which one do you mean?"
            )
            offered = tuple((f"r{n}", name) for n, name in enumerate(several))
            return Now("ask", first, choices=(*offered, ("stop", "Stop")), key="repository")
        repository = str(several[int(chosen.removeprefix("r"))])
    if repository and not _REPOSITORY.fullmatch(repository):
        login = await ctx.one("SELECT github_login FROM github_account_links WHERE user_id = :u", u=ctx.user_id)
        if login is None or "/" in repository:
            raise Cannot("no-such-repository", f"'{repository}' is no repository. It is written as owner/name.")
        repository = f"{login.github_login}/{repository}"
    if not repository and not folder:
        raise Cannot("incomplete", "Say which repository on GitHub, or which folder on this computer.")
    there = await _is_there(ctx, repository, folder)
    made = ctx.kept.get("project_id") or (str(there.id) if there else "")
    if made:
        ctx.kept["project"] = made
        said = "is added" if ctx.kept.get("did") else f"was here already, in {there.path}, so I use that one"
        return Now("done", f"{there.name if there else repository or name} {said}.", Show(f"/projects/{made}"))
    if repository and (empty := await _empty_one(ctx, repository, folder)) is not None:
        # The folder is there, connected, and has nothing in it. The repository goes into it, and nobody connects anything twice.
        call = Call("PUT", f"/projects/{empty.id}/repository", {"repo_full_name": repository}, {"id": "project_id"})
        say = f"Getting {repository} from GitHub into {empty.path}."
        return Now("do", say, Show(f"/projects/{empty.id}"), (call,))
    if repository:
        own = repository.split("/")[1]
        # "In this folder" means a place for the repository, unless the folder is already called like it.
        parent = (
            re.sub(r"[\\/][^\\/]+$", "", folder) if folder and _last(folder).casefold() == own.casefold() else folder
        )
        body: dict[str, Any] = {"repo_full_name": repository, "parent_directory": parent}
        if ctx.kept.get("missing_folder") and ctx.word("folder") == "make":
            body["make_folder"] = True
        call = Call("POST", "/projects/from-github", body, {"id": "project_id"})
        into = (Spot("testid:project-parent-directory", parent),) if parent else ()
        spots = (
            Spot("open:Add a project"),
            Spot("testid:repo-picker-search", own),
            Spot(f"testid:repo-option-{repository}"),
            *into,
            Spot("text:Create project"),
        )
        where = f" into {parent}" if parent else ""
        return Now("do", f"Adding {repository}{where}.", Show("/projects", spots), (call,))
    title = name or _last(folder)
    call = Call(
        "POST", "/projects", {"name": title, "path": folder, "repo_url": None, "settings": {}}, {"id": "project_id"}
    )
    spots = (
        Spot("open:Add a project"),
        Spot("open:In a folder on my computer"),
        Spot("id:project-name", title),
        Spot("id:project-path", folder),
        Spot("text:Create project"),
    )
    return Now("do", f"Adding {_last(folder)}.", Show("/projects", spots), (call,))


async def _is_there(ctx: Ctx, repository: str, folder: str) -> Any:
    """The project that is meant, when it is here already. The same repository in another folder is another project."""
    clause = tenant_clause(ctx.tenant_id)
    rows = await ctx.rows(
        f"SELECT id, name, path FROM projects WHERE {clause} AND archived_at IS NULL "  # noqa: S608
        + ("AND lower(settings ->> 'repo_full_name') = lower(:r) " if repository else "")
        + "ORDER BY created_at DESC",
        **({"r": repository} if repository else {}),
        **tenant_params(ctx.tenant_id),
    )
    if not folder:
        return rows[0] if rows else None
    places = {folder, f"{folder}/{repository.split('/')[1]}"} if repository else {folder}
    return next((row for row in rows if any(same_folder(str(row.path or ""), one) for one in places)), None)


async def _empty_one(ctx: Ctx, repository: str, folder: str) -> Any:
    """A project that was made for this folder and in which nothing was ever found."""
    if not folder:
        return None
    if holds_something(folder):
        return (
            None  # nothing was read there, and something lies in it all the same: a repository gets a folder of its own
        )
    rows = await ctx.rows(
        f"SELECT id, path FROM projects WHERE {tenant_clause(ctx.tenant_id)} AND archived_at IS NULL "  # noqa: S608
        "AND settings ->> 'repo_full_name' IS NULL AND NOT EXISTS (SELECT 1 FROM file_tree f WHERE f.project_id = projects.id) "
        "ORDER BY created_at DESC",
        **tenant_params(ctx.tenant_id),
    )
    places = (folder, f"{folder}/{repository.split('/')[1]}")
    return next((row for row in rows if any(same_folder(str(row.path or ""), one) for one in places)), None)


def nothing_there(source: ProjectSource) -> Cannot | None:
    """The folder was read and is empty. That is an error of its own, because there is an answer to it: where the project really is."""
    if source.state != EMPTY or source.repository or source.elsewhere:
        return None
    return Cannot("empty-folder", source.for_people())


async def _read_project(ctx: Ctx) -> Now:
    source = await project_source(ctx.session, ctx.project)
    if source is None:
        raise Cannot("no-project", "The project is gone.")
    show = Show(f"/readiness?project={ctx.project}")
    if not source.agent_connected:
        raise Cannot("no-agent", source.for_people())
    if source.state == APPROVAL:
        return Now("user", "Copying the project waits for your yes on the approvals page.", Show("/approvals"))
    if source.busy:
        return Now("wait", source.for_people().split(".")[0] + ".", show)
    if not ctx.kept.get("did"):
        return Now("do", "Reading the project.", show, (Call("POST", f"{ctx.path}/source"),))
    row = await ctx.one("SELECT settings -> 'last_read' ->> 'at' AS at FROM projects WHERE id = :p", p=ctx.project)
    if source.state == HERE and not source.problem and row and row.at and _later(row.at, ctx.began):
        return Now("done", f"Read {source.files} files.", show)
    if (nothing := nothing_there(source)) is not None:
        raise nothing
    if source.problem or source.state != HERE:
        raise Cannot("not-read", source.for_people())
    return Now("wait", "Waiting for the agent to read it.", show)


def _later(moment: str, than: str) -> bool:
    try:
        return datetime.fromisoformat(moment) >= datetime.fromisoformat(than)
    except (TypeError, ValueError):
        return True


async def _archive(ctx: Ctx) -> Now:
    project = await ctx.named_project()
    if project.archived_at is not None:
        return Now("done", f"{project.name} is in the archive.")
    spot = Spot(f"testid:more-{project.id}")
    call = Call("POST", f"/projects/{project.id}/archive", {"reason": _WHY})
    return ctx.once(
        call, say=f"Archiving {project.name}.", done=f"{project.name} is archived.", show=Show("/projects", (spot,))
    )


async def _unarchive(ctx: Ctx) -> Now:
    project = await ctx.named_project()
    if project.archived_at is None:
        return Now("done", f"{project.name} is not in the archive.")
    call = Call("POST", f"/projects/{project.id}/unarchive", {"reason": _WHY})
    return ctx.once(call, say=f"Bringing {project.name} back.", done=f"{project.name} is back.", show=Show("/projects"))


async def _delete_project(ctx: Ctx) -> Now:
    if ctx.kept.get("did"):
        return Now("done", f"{ctx.kept.get('name', 'The project')} is deleted.", Show("/projects"))
    project = await ctx.named_project()
    ctx.kept["name"] = project.name
    call = Call("DELETE", f"/projects/{project.id}", {"reason": _WHY, "confirm_name": project.name})
    show = Show("/projects", (Spot(f"testid:more-{project.id}"),))
    return ctx.once(call, say=f"Deleting {project.name}.", done="", show=show)


async def _star(ctx: Ctx) -> Now:
    project = await ctx.named_project()
    call = Call("PUT" if ctx.on() else "DELETE", f"/projects/{project.id}/favourite")
    done = f"{project.name} is {'a favourite now' if ctx.on() else 'no favourite any more'}."
    return ctx.once(
        call, say="Changing the star.", done=done, show=Show("/projects", (Spot(f"testid:favourite-{project.id}"),))
    )


async def _tag(ctx: Ctx) -> Now:
    tag = ctx.arg("tag").lower()
    path = f"{ctx.path}/tags"
    call = Call("PUT", path, {"tag": tag}) if ctx.on() else Call("DELETE", f"{path}/{tag}")
    spots = (Spot("id:tag-draft", tag),) if ctx.on() else (Spot(f"testid:remove-tag-{tag}"),)
    done = f"The tag '{tag}' is {'there' if ctx.on() else 'removed'}."
    return ctx.once(call, say=f"Changing the tag '{tag}'.", done=done, show=Show(ctx.path, spots))


# ─── environments ─────────────────────────────────────────────────────────────

_KINDS: Final = ("development", "test", "staging", "production")


async def _add_environment(ctx: Ctx) -> Now:
    name = ctx.arg("name") or ctx.arg("kind")
    kind = ctx.arg("kind").lower() or (name.lower() if name.lower() in _KINDS else "development")
    if kind not in _KINDS:
        raise Cannot("incomplete", f"'{kind}' is no kind of environment. There are: {', '.join(_KINDS)}.")
    if await ctx.one(
        "SELECT 1 FROM environments WHERE project_id = :p AND lower(name) = lower(:n)", p=ctx.project, n=name
    ):
        return Now(
            "done",
            f"The environment '{name}' is there.",
            Show(ctx.part("environments"), (Spot(f"testid:environment-{name}"),)),
        )
    show = Show(
        ctx.part("environments"), (Spot("label:Name", name), Spot("label:Kind", kind), Spot("text:Add environment"))
    )
    # Whether a person confirms each deployment is left at the safe default. The user can say otherwise, and is then asked.
    body = {"name": name, "kind": kind}
    return Now("do", f"Adding the environment '{name}'.", show, (Call("POST", f"{ctx.path}/environments", body),))


async def _confirmation(ctx: Ctx) -> Now:
    environment = await ctx.environment()
    spot = Spot(f"testid:environment-gate-{environment.name}")
    if environment.requires_approval is ctx.on():
        told = "a person confirms each deployment" if ctx.on() else "deployments start without a person"
        return Now("done", f"In '{environment.name}' {told}.", Show(ctx.part("environments"), (spot,)))
    call = Call("PATCH", f"{ctx.path}/environments/{environment.id}", {"requires_approval": ctx.on()})
    return Now(
        "do",
        f"Changing who confirms deployments to '{environment.name}'.",
        Show(ctx.part("environments"), (spot,)),
        (call,),
    )


async def _remove_environment(ctx: Ctx) -> Now:
    environment = await ctx.environment(needed=not ctx.kept.get("did"))
    if environment is None:
        return Now("done", f"The environment '{ctx.arg('environment')}' is removed.", Show(ctx.part("environments")))
    call = Call("DELETE", f"{ctx.path}/environments/{environment.id}")
    show = Show(ctx.part("environments"), (Spot(f"testid:environment-{environment.name}"),))
    return ctx.once(call, say=f"Removing '{environment.name}'.", done=f"'{environment.name}' is removed.", show=show)


# ─── the agent ────────────────────────────────────────────────────────────────


#: How often the page asks while an agent changes over. It takes a few seconds.
_ROUNDS_TO_COME_BACK: Final = 12


async def _connect_agent(ctx: Ctx) -> Now:
    if await ctx.agent_connected():
        return Now("done", "Your computer is connected.")
    project = await ctx.one("SELECT name, path FROM projects WHERE id = :p", p=ctx.project)
    # Their computer may be connected already, for another project. Then one click is enough, and no terminal.
    theirs = await computer_in_use(ctx.session, user_id=ctx.user_id, project_id=ctx.project)
    if ctx.kept.get("handed_over") and not ctx.kept.get("by_command"):
        # The agent ends one connection and opens the next. When that takes too long, the command below is the way.
        ctx.kept["waited"] = int(ctx.kept.get("waited") or 0) + 1
        if ctx.kept["waited"] <= _ROUNDS_TO_COME_BACK:
            return Now("wait", f"Your computer changes over to {project.name}.")
    elif theirs is not None and not theirs["busy"] and not ctx.kept.get("by_command"):
        answer = ctx.word("computer")
        if answer == "switch":
            ctx.kept["handed_over"] = True
            call = Call("POST", f"{ctx.path}/computer", {"device_id": str(theirs["device_id"])})
            return Now("do", f"Your computer works for {project.name} from now on.", None, (call,))
        if answer != "command":
            return Now(
                "ask",
                f"Your computer is connected, and works for {theirs['project_name']} at the moment. Shall it work for "
                f"{project.name} from now on?",
                choices=(
                    ("switch", f"Yes, work for {project.name}"),
                    ("command", "Take another computer"),
                    ("stop", "Stop"),
                ),
                key="computer",
            )
        ctx.kept["by_command"] = True
    # Starting the program again is not enough: it goes on with the project it served last, and that may be another one.
    # The command with a new code is right in every case.
    here_before = await ctx.one(
        "SELECT a.agent_version FROM agent_devices a JOIN projects p ON p.id = a.project_id WHERE a.last_seen IS NOT NULL "
        "AND p.tenant_id IS NOT DISTINCT FROM CAST(:t AS uuid) ORDER BY a.last_seen DESC LIMIT 1",
        t=ctx.tenant_id,
    )
    say = (
        f"Copy this command, paste it into a terminal and press Enter. It connects your computer to {project.name}, and the window has "
        "to stay open. I go on by myself as soon as it is connected."
    )
    spots = (Spot("testid:mint-code"), Spot("testid:copy-connect-command"))
    pair = {
        "project_id": str(ctx.project),
        "folder": str(project.path or ""),
        "installed": here_before is not None,
        "version": str(here_before.agent_version or "") if here_before is not None else "",
    }
    return Now("user", say, Show(f"/pairing?project={ctx.project}", spots), pair=pair)


async def _revoke_agent(ctx: Ctx) -> Now:
    if ctx.kept.get("did"):
        return Now("done", "The computer is disconnected. Pairing it again needs a new code.", Show("/pairing"))
    device = await ctx.one(
        "SELECT id FROM agent_devices WHERE project_id = :p AND status = 'active' ORDER BY last_seen DESC NULLS LAST LIMIT 1",
        p=ctx.project,
    )
    if device is None:
        return Now("done", "No computer is connected to this project.")
    show = Show(f"/pairing?project={ctx.project}", (Spot(f"testid:revoke-{device.id}"),))
    return ctx.once(
        Call("DELETE", f"/agents/{device.id}", {"reason": _WHY}), say="Disconnecting the computer.", done="", show=show
    )


def _maybe_github(args: Mapping[str, str]) -> frozenset[str]:
    return frozenset({"github"}) if args.get("repository") else frozenset()


ABILITIES: Final = (
    Ability(
        "open_page",
        "take the user to a page",
        _open_page,
        {
            "page": "one of: " + ", ".join(BY_WORD),
            "part": "for the page of a project, one of its tabs: " + ", ".join(PARTS),
        },
        ("page",),
        needs=NOTHING,
        label=lambda a: f"Open the page '{a.get('page')}'",
    ),
    Ability(
        "use_project",
        "work on another project from here on; the steps after it are about that one",
        _use_project,
        {"project": "its name"},
        ("project",),
        needs=NOTHING,
        label=lambda a: f"Go to the project {named(a, 'project', '')}",
    ),
    Ability(
        "add_project",
        "make a project from a repository on GitHub or from a folder on the user's computer; the steps after it are about it. The same "
        "repository in another folder is another project, so when they name a folder this is the step, also when a project of that "
        "repository is here already",
        _add_project,
        {
            "repository": "owner/name on GitHub",
            "folder": "the full path of a folder: with a repository the folder it is to be put into, otherwise the folder the project is in",
            "name": "only for a folder without a repository",
        },
        needs=_maybe_github,
        label=lambda a: (
            f"Get {a['repository']} from GitHub{' into ' + a['folder'] if a.get('folder') else ''}"
            if a.get("repository")
            else f"Add the project {_last(a.get('folder', ''))}"
        ),
    ),
    Ability(
        "connect_agent",
        "have the user's computer connected to the project; the user runs one command, and the job waits for it",
        _connect_agent,
        needs=PROJECT,
        label=lambda _: "Connect your computer",
    ),
    Ability(
        "disconnect_agent",
        "end the connection of the computer to this project",
        _revoke_agent,
        care="alone",
        label=lambda _: "Disconnect the computer",
        means="The agent loses its access, and connecting it again needs a new code.",
    ),
    Ability(
        "read_project",
        "get the project's files if they are not there yet, and read them again",
        _read_project,
        needs=AGENT,
        label=lambda _: "Read the project",
    ),
    Ability(
        "archive_project",
        "put a project away without deleting anything",
        _archive,
        {"project": "its name, or nothing for this one"},
        care="yes",
        label=lambda a: f"Archive {named(a, 'project', 'this project')}",
    ),
    Ability(
        "unarchive_project",
        "bring a project back from the archive",
        _unarchive,
        {"project": "its name"},
        label=lambda a: f"Bring back {named(a, 'project', 'this project')}",
    ),
    Ability(
        "delete_project",
        "delete a project from ForgeOps with everything ForgeOps knows about it",
        _delete_project,
        {"project": "its name, or nothing for this one"},
        care="alone",
        label=lambda a: f"Delete {named(a, 'project', 'this project')}",
        means="Its plans, history, values and rules go with it, and nobody can bring them back. The files on your computer stay.",
    ),
    Ability(
        "star_project",
        "mark a project as a favourite, or take that back",
        _star,
        {"project": "its name, or nothing for this one", "on": "on or off"},
        label=lambda a: f"{'Remove the star of' if a.get('on') == 'off' else 'Star'} {named(a, 'project', 'this project')}",
    ),
    Ability(
        "tag_project",
        "add or remove a tag",
        _tag,
        {"tag": "one word", "on": "on or off"},
        ("tag",),
        label=lambda a: f"{'Remove' if a.get('on') == 'off' else 'Add'} the tag '{a.get('tag')}'",
    ),
    Ability(
        "add_environment",
        "add an environment to the project",
        _add_environment,
        {"name": "its name", "kind": "one of: " + ", ".join(_KINDS)},
        ("name",),
        label=lambda a: f"Add the environment '{a.get('name')}'",
    ),
    Ability(
        "confirm_deployments",
        "say whether a person has to confirm each deployment to an environment",
        _confirmation,
        {"environment": "its name", "on": "on: a person confirms; off: they start by themselves"},
        ("environment", "on"),
        careful=lambda a: "alone" if a.get("on", "").lower() in {"off", "no", "false"} else "free",
        label=lambda a: f"{'Let deployments start by themselves in' if a.get('on') == 'off' else 'Have deployments confirmed in'} '{a.get('environment')}'",
        means="Deployments then change this environment without anybody having looked.",
    ),
    Ability(
        "remove_environment",
        "remove an environment",
        _remove_environment,
        {"environment": "its name"},
        ("environment",),
        care="alone",
        label=lambda a: f"Remove the environment '{a.get('environment')}'",
        means="Its variables and the history of its deployments go with it. What runs there goes on running, and ForgeOps loses sight of it.",
    ),
)

__all__ = ["ABILITIES", "nothing_there"]
