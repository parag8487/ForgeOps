# SPDX-License-Identifier: Apache-2.0
"""Projects, their environments, and the pages of ForgeOps."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Final

from ...core.project_source import APPROVAL, HERE, project_source
from ...core.tenancy import tenant_clause, tenant_params
from ..doing import AGENT, NOTHING, PROJECT, Ability, Call, Cannot, Ctx, Now, Show, Spot, named

_WHY: Final = "Asked for in the chat with the engineer"
_REPOSITORY: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+")

#: Pages by the word the model uses for them.
PAGES: Final[Mapping[str, str]] = {
    "home": "/",
    "projects": "/projects",
    "project": "{project}",
    "plan": "{project}/deploy",
    "deployments": "/deployments",
    "run": "{run}",
    "readiness": "/readiness?project={id}",
    "analysis": "/analysis",
    "approvals": "/approvals",
    "vault": "/vault?project={id}",
    "models": "/models",
    "integrations": "/settings/integrations",
    "pairing": "/pairing?project={id}",
    "monitoring": "/monitoring",
    "incidents": "/incidents?project={id}",
    "audit": "/audit",
    "policies": "/policies",
    "lessons": "/lessons",
}


def _last(folder: str) -> str:
    """The name of a folder without the way to it."""
    return re.split(r"[\\/]", folder.rstrip("\\/"))[-1]


async def _open_page(ctx: Ctx) -> Now:
    page = ctx.arg("page").lower().strip("/")
    where = PAGES.get(page)
    if where is None:
        raise Cannot("no-such-page", f"There is no page '{ctx.arg('page')}'. There are: {', '.join(PAGES)}.")
    if "{" in where and ctx.project_id is None:
        where = "/projects"
    elif where == "{run}":
        run = await ctx.one(
            "SELECT id FROM autonomous_deployments WHERE project_id = :p ORDER BY created_at DESC LIMIT 1",
            p=ctx.project,
        )
        where = f"{ctx.path}/autonomous-deploy/{run.id}" if run else f"{ctx.path}/deploy"
    path = where.replace("{project}", ctx.path if ctx.project_id else "").replace("{id}", str(ctx.project_id))
    return Now("done", "Here it is.", Show(path), link=(path, "Open it"))


async def _use_project(ctx: Ctx) -> Now:
    project = await ctx.named_project()
    ctx.kept["project"] = str(project.id)
    return Now("done", f"We are working on {project.name} now.", Show(f"/projects/{project.id}"))


async def _add_project(ctx: Ctx) -> Now:
    repository, folder, name = ctx.arg("repository"), ctx.arg("folder"), ctx.arg("name")
    repository = re.sub(r"^https?://github\.com/|\.git$|/$", "", repository)
    if repository and not _REPOSITORY.fullmatch(repository):
        login = await ctx.one("SELECT github_login FROM github_account_links WHERE user_id = :u", u=ctx.user_id)
        if login is None or "/" in repository:
            raise Cannot("no-such-repository", f"'{repository}' is no repository. It is written as owner/name.")
        repository = f"{login.github_login}/{repository}"
    if not repository and not folder:
        raise Cannot("incomplete", "Say which repository on GitHub, or which folder on this computer.")
    # One that is there already is used. That is also how an interrupted step finds what it had made.
    clause = tenant_clause(ctx.tenant_id)
    there = await ctx.one(
        f"SELECT id, name FROM projects WHERE {clause} AND archived_at IS NULL AND "  # noqa: S608
        + ("lower(settings ->> 'repo_full_name') = lower(:w)" if repository else "lower(path) = lower(:w)")
        + " ORDER BY created_at DESC LIMIT 1",
        w=repository or folder,
        **tenant_params(ctx.tenant_id),
    )
    made = ctx.kept.get("project_id") or (str(there.id) if there else "")
    if made:
        ctx.kept["project"] = made
        said = "is added" if ctx.kept.get("did") else "was here already, so I use that one"
        return Now("done", f"{there.name if there else repository or name} {said}.", Show(f"/projects/{made}"))
    if repository:
        call = Call("POST", "/projects/from-github", {"repo_full_name": repository}, {"id": "project_id"})
        spots = (Spot("testid:repo-picker-search", repository.split("/")[1]), Spot("text:Create project"))
    else:
        title = name or _last(folder)
        body = {"name": title, "path": folder, "repo_url": None, "settings": {}}
        call = Call("POST", "/projects", body, {"id": "project_id"})
        spots = (
            Spot("open:In a folder on my computer"),
            Spot("id:project-name", title),
            Spot("id:project-path", folder),
            Spot("text:Create project"),
        )
    return Now("do", f"Adding {repository or _last(folder)}.", Show("/projects", spots), (call,))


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
    spot = Spot(f"testid:archive-{project.id}")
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
    show = Show("/projects", (Spot(f"testid:delete-{project.id}"),))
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
        return Now("done", f"The environment '{name}' is there.", Show(ctx.path, (Spot(f"testid:environment-{name}"),)))
    show = Show(ctx.path, (Spot("label:Name", name), Spot("label:Kind", kind), Spot("text:Add environment")))
    # Whether a person confirms each deployment is left at the safe default. The user can say otherwise, and is then asked.
    body = {"name": name, "kind": kind}
    return Now("do", f"Adding the environment '{name}'.", show, (Call("POST", f"{ctx.path}/environments", body),))


async def _confirmation(ctx: Ctx) -> Now:
    environment = await ctx.environment()
    spot = Spot(f"testid:environment-gate-{environment.name}")
    if environment.requires_approval is ctx.on():
        told = "a person confirms each deployment" if ctx.on() else "deployments start without a person"
        return Now("done", f"In '{environment.name}' {told}.", Show(ctx.path, (spot,)))
    call = Call("PATCH", f"{ctx.path}/environments/{environment.id}", {"requires_approval": ctx.on()})
    return Now("do", f"Changing who confirms deployments to '{environment.name}'.", Show(ctx.path, (spot,)), (call,))


async def _remove_environment(ctx: Ctx) -> Now:
    environment = await ctx.environment(needed=not ctx.kept.get("did"))
    if environment is None:
        return Now("done", f"The environment '{ctx.arg('environment')}' is removed.", Show(ctx.path))
    call = Call("DELETE", f"{ctx.path}/environments/{environment.id}")
    show = Show(ctx.path, (Spot(f"testid:environment-{environment.name}"),))
    return ctx.once(call, say=f"Removing '{environment.name}'.", done=f"'{environment.name}' is removed.", show=show)


# ─── the agent ────────────────────────────────────────────────────────────────


async def _connect_agent(ctx: Ctx) -> Now:
    if await ctx.agent_connected():
        return Now("done", "Your computer is connected.")
    project = await ctx.one("SELECT name, path FROM projects WHERE id = :p", p=ctx.project)
    # Starting the program again is not enough: it goes on with the project it served last, and that may be another one.
    # The command with a new code is right in every case.
    here_before = await ctx.one(
        "SELECT 1 FROM agent_devices a JOIN projects p ON p.id = a.project_id WHERE a.last_seen IS NOT NULL "
        "AND p.tenant_id IS NOT DISTINCT FROM CAST(:t AS uuid) LIMIT 1",
        t=ctx.tenant_id,
    )
    say = (
        f"Copy this command, paste it into a terminal and press Enter. It connects your computer to {project.name}, and the window has "
        "to stay open. I go on by myself as soon as it is connected."
    )
    spots = (Spot("testid:mint-code"), Spot("testid:copy-connect-command"))
    pair = {"project_id": str(ctx.project), "folder": str(project.path or ""), "installed": here_before is not None}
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
        {"page": "one of: " + ", ".join(PAGES)},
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
        "make a project from a repository on GitHub or from a folder on the user's computer; the steps after it are about it",
        _add_project,
        {"repository": "owner/name on GitHub", "folder": "or the full path of a folder", "name": "for a folder"},
        needs=_maybe_github,
        label=lambda a: f"Add the project {a.get('repository') or _last(a.get('folder', ''))}".strip(),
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

__all__ = ["ABILITIES", "PAGES"]
