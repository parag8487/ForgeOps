# SPDX-License-Identifier: Apache-2.0
"""What a commit contains, and what it says.

A repository the project already lives in gets the plan's files and nothing else: whatever else changed on the user's
computer is theirs to commit. A repository of its own gets the whole project.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.plan_contract import included_files
from ..core.plan_store import load_plan
from ..core.project_dossier import load_project_dossier
from .autonomous_service import plan_steps
from .github_publish import PublishError
from .workspace_files import collect_workspace_files

if TYPE_CHECKING:
    from .autonomous_models import AutonomousDeployment


@dataclass(frozen=True, slots=True)
class Outgoing:
    files: dict[str, bytes]
    title: str
    message: str
    body: str


async def files_for_github(
    session: AsyncSession, run: AutonomousDeployment, *, repository: str, context: Any = None
) -> Outgoing:
    purposes, step = await _planned(session, run)
    project = (
        (await session.execute(text("SELECT repo_url, settings FROM projects WHERE id = :p"), {"p": run.project_id}))
        .mappings()
        .first()
    ) or {}
    lives_there = repository.lower() in _own_names(project)
    folder = workspace_of(run, context)
    only = set(purposes) if purposes and lives_there else None
    files = _from_folder(folder, only) if folder is not None else await _from_index(session, run, only)
    if not files:
        raise PublishError("The project has no file to publish.", user_must=True)

    title = str(step.get("title") or "Publish the project")
    listed = "\n".join(f"- `{path}`: {purposes[path]}" for path in sorted(purposes) if path in files)
    parts = [str(step.get("what_happens") or ""), listed, "Planned and written with ForgeOps."]
    body = "\n\n".join(part for part in parts if part)
    return Outgoing(files, title, f"{title}\n\n{listed}".strip(), body)


def workspace_of(run: AutonomousDeployment, context: Any = None) -> Path | None:
    """The project's folder when this server can read it, which it can only when both are on the same computer."""
    from .autonomous_gates import _get_ctx, resolve_workspace_path

    configuration = run.configuration or {}
    recorded = (
        (configuration.get("source_preparation") or {}).get("workspace_path")
        or _get_ctx(context, "workspace_dir")
        or _get_ctx(context, "workspace_path")
    )
    if not recorded:
        return None
    folder = resolve_workspace_path(recorded)
    return folder if folder.is_dir() else None


@asynccontextmanager
async def project_folder(session: AsyncSession, run: AutonomousDeployment, context: Any = None) -> AsyncIterator[Path]:
    """The project's folder, or a temporary one with the files of the last scan when this server cannot read it."""
    if (folder := workspace_of(run, context)) is not None:
        yield folder
        return
    with TemporaryDirectory(prefix="forgeops-") as temporary:
        inside = Path(temporary).resolve()
        for path, body in (await _from_index(session, run, None)).items():
            target = (inside / path).resolve()
            if target.is_relative_to(inside):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
        yield inside


async def _planned(session: AsyncSession, run: AutonomousDeployment) -> tuple[dict[str, str], Mapping[str, Any]]:
    """The files of the run's plan with what each is for, including those a repair added, and its GitHub step."""
    step = next((s for s in plan_steps(run) if s.get("kind") == "github"), {})
    plan_id = (run.configuration or {}).get("plan_id")
    plan = await load_plan(session, plan_id=plan_id) if plan_id else None
    if plan is None:
        return {}, step
    purposes = {f.path: f.purpose for f in included_files(plan.files)}
    for path in step.get("files") or []:
        purposes.setdefault(str(path), "used by this step")
    for entry in plan.history:
        for change in entry.get("changes") or []:
            purposes.setdefault(str(change["path"]), str(change["why"]))
    return purposes, step


def _own_names(project: Mapping[str, Any]) -> set[str]:
    settings = project.get("settings")
    named = str(settings.get("repo_full_name") or "") if isinstance(settings, Mapping) else ""
    found = re.search(r"github\.com[/:]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", str(project.get("repo_url") or ""))
    return {n.lower() for n in (named, found.group(1) if found else "") if n}


def _from_folder(folder: Path, only: set[str] | None) -> dict[str, bytes]:
    if only is None:
        return dict(collect_workspace_files(folder, target="github", application_root="."))
    inside = folder.resolve()
    return {
        path: target.read_bytes()
        for path in sorted(only)
        if (target := (folder / path).resolve()).is_relative_to(inside) and target.is_file()
    }


async def _from_index(session: AsyncSession, run: AutonomousDeployment, only: set[str] | None) -> dict[str, bytes]:
    """The files as they were last scanned. A scan leaves out what it may not or cannot read, and that is said."""
    dossier = await load_project_dossier(session, project_id=run.project_id)
    if dossier is None:
        return {}
    wanted = dossier.paths if only is None else dossier.paths & only
    unread = {s.path for s in dossier.skipped if "secret" not in s.reason}
    unread |= {f.path for f in dossier.files if f.redacted or f.body is None}
    if lost := sorted(wanted & unread):
        shown = ", ".join(lost[:5]) + (f" and {len(lost) - 5} more" if len(lost) > 5 else "")
        raise PublishError(
            f"This server cannot read the project's folder, and the scan does not hold these files whole: {shown}. Commit "
            "them with Git, or run ForgeOps where the folder is.",
            user_must=True,
        )
    return {path: body.encode("utf-8") for path, body in dossier.bodies.items() if path in wanted}
