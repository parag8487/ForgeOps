# SPDX-License-Identifier: Apache-2.0
"""Brings a project that was made from GitHub to the user's computer, and reads it.

Nobody has to press anything for that: the repository and the folder were chosen when the project was made. What is left is an
agent that is connected, and the caretaker looks for one every few seconds.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Final

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.models import UserRole
from ..auth.principal import Principal
from ..core.db import apply_tenant_context
from ..core.errors import ProblemException, problem
from ..core.project_source import CONNECTED_SECONDS, FOLDER_MISSING
from ..integrations.github_link import GitHubLinkError, GitHubLinkNotFoundError

logger = logging.getLogger(__name__)

_EVERY_SECONDS: Final = 3.0
_READ_SECONDS: Final = 900.0

#: What there is to do, for projects whose agent is connected. A copy is started by itself once: where one was tried or turned
#: down before, a person decides.
_DUE: Final = (
    "SELECT p.id, p.settings ->> 'read_due' AS read_for, (SELECT array_agg(a.id) FROM agent_devices a WHERE a.project_id = p.id "
    "AND a.status = 'active') AS devices, (SELECT e.actor_user_id FROM audit_events e WHERE e.project_id = p.id "
    "AND e.action = 'project_imported' ORDER BY e.seq LIMIT 1) AS made_by FROM projects p WHERE p.archived_at IS NULL "
    "AND EXISTS (SELECT 1 FROM agent_devices a WHERE a.project_id = p.id AND a.status = 'active' "
    "AND a.last_seen > now() - make_interval(secs => :connected)) "
    "AND (p.settings ->> 'read_due' IS NOT NULL OR (p.settings ->> 'clone_state' = 'awaiting_clone' "
    "AND NOT EXISTS (SELECT 1 FROM file_tree f WHERE f.project_id = p.id) "
    "AND NOT EXISTS (SELECT 1 FROM change_sets c WHERE c.project_id = p.id AND c.operation = 'repository.clone' "
    # One that was approved and never sent, because the agent had just gone, is no try.
    "AND c.status <> 'approved')))"
)


class ProjectKeeper:
    def __init__(
        self,
        *,
        sessionmaker: Any,
        redis: Any,
        chokepoint: Callable[[], Any],
        links: Callable[[], Any],
        live: Callable[[uuid.UUID], Awaitable[bool]],
    ) -> None:
        self._sessionmaker = sessionmaker
        self._redis = redis
        self._chokepoint = chokepoint
        self._links = links
        #: Whether a device can be sent something now. An agent that has just been paired was seen, and cannot yet.
        self._live = live
        self._at_work: set[asyncio.Task[None]] = set()

    # ─── the two things it does ──────────────────────────────────────────────

    async def fetch(self, session: AsyncSession, *, project: Mapping[str, Any], principal: Principal) -> Any:
        """Have the agent copy the repository. Governance decides, and may ask for an approval first."""
        settings = project.get("settings") or {}
        if not isinstance(settings, Mapping) or not settings.get("repo_full_name"):
            raise problem(
                "repository-import-failed",
                detail="This project was not created from a GitHub repository, so there is nothing to clone. "
                "A project created with a local path is already pointing at a directory.",
            )
        folder = str(project.get("path") or "")
        name = folder.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            try:
                credential = await self._links().usable_token(
                    session, user_id=principal.user_id, tenant_id=principal.tenant_id, client=client
                )
            except GitHubLinkNotFoundError as exc:
                raise problem(
                    "github-link-absent",
                    detail="No GitHub account is linked to this user, so the clone cannot authenticate.",
                ) from exc
            except GitHubLinkError as exc:
                raise problem("github-link-failed", detail=str(exc)) from exc
        submission = await self._chokepoint().clone_repository(
            session,
            project_id=project["id"],
            principal=principal,
            repo_full_name=str(settings["repo_full_name"]),
            clone_url=str(settings.get("clone_url") or ""),
            parent_directory=folder[: len(folder) - len(name)].rstrip("/\\"),
            directory_name=name,
            branch=str(settings.get("repo_default_branch") or ""),
            credential=credential,
            reason=f"requested by {principal.email or principal.user_id}",
            environment="dev",
        )
        # On its way, and not done: that is what the agent's answer says.
        state = "cloning" if submission.outcome == "applying" else "awaiting_clone"
        await self._note(session, project["id"], {"clone_state": state}, without=("clone_problem", "last_read"))
        await session.commit()
        return submission

    async def read(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        principal: Principal,
        timeout_seconds: float = _READ_SECONDS,
    ) -> Mapping[str, Any]:
        """Have the agent read the project. Reading nothing is not a success, and what came of it is kept."""
        await self._note(
            session, project_id, {"reading_since": datetime.now(UTC).isoformat()}, without=("read_due", "last_read")
        )
        await session.commit()
        kept: dict[str, Any] = {"files": 0, "problem": "", "gone": False, "folder": ""}
        try:
            result = await self._chokepoint().read_inventory(
                session,
                project_id=project_id,
                principal=principal,
                operation="scan.full",
                args={"project_id": str(project_id)},
                timeout_seconds=timeout_seconds,
            )
            kept |= {"files": await _count(session, project_id, result), "folder": str(result.get("folder") or "")}
            if kept["files"] == 0:
                kept["problem"] = "the agent looked and found no files there"
                raise problem(
                    "agent-error",
                    detail="The agent read the folder and found no files in it, so there is nothing to score yet."
                    + (f" It works in {kept['folder']}." if kept["folder"] else ""),
                )
            return result
        except ProblemException as refused:
            told = refused.problem.detail = _plain(str(refused.problem.detail or refused.problem.title))
            kept |= {"problem": kept["problem"] or told, "gone": FOLDER_MISSING in told}
            raise
        except Exception as error:
            kept["problem"] = f"{type(error).__name__}"
            raise
        finally:
            await session.rollback()
            await self._note(
                session,
                project_id,
                {"last_read": kept | {"at": datetime.now(UTC).isoformat()}},
                without=("reading_since", "read_due"),
            )
            await session.commit()

    async def ask_to_read(self, session: AsyncSession, *, project_id: uuid.UUID, principal: Principal) -> None:
        """Read it in the background, so that nobody has to keep a page open."""
        await self._note(session, project_id, {"read_due": str(principal.user_id)}, without=("last_read",))
        await session.commit()

    # ─── what follows from a copy that has ended ─────────────────────────────

    async def settle(
        self, session: AsyncSession, *, change_set_id: uuid.UUID, succeeded: bool, report: Mapping[str, Any] | None
    ) -> None:
        """A change set has ended. When it was a copy of a project, that project is read next, or says why it is not there."""
        copy = (
            await session.execute(
                text(
                    "SELECT project_id, created_by FROM change_sets WHERE id = :id AND operation = 'repository.clone'"
                ),
                {"id": change_set_id},
            )
        ).first()
        if copy is None:
            return
        if succeeded:
            due = {"read_due": str(copy.created_by)} if copy.created_by else {}
            await self._note(session, copy.project_id, due, without=("clone_state", "clone_problem", "last_read"))
            return
        why = str((report or {}).get("error") or (report or {}).get("output") or "the agent gave no reason")
        await self._note(
            session,
            copy.project_id,
            {"clone_state": "clone_failed", "clone_problem": _plain(why)},
            without=("read_due",),
        )

    # ─── the caretaker ───────────────────────────────────────────────────────

    async def run(self) -> None:
        """Look for something to do every few seconds, for as long as the process lives."""
        while True:
            await asyncio.sleep(_EVERY_SECONDS)
            try:
                await self.look()
            except Exception:  # noqa: BLE001 - the next look may work again
                logger.warning("keeper: could not look for projects to fetch or read", exc_info=True)

    async def look(self) -> int:
        """Start what is due, each piece on its own. Of several servers one does it. Returns how many were started."""
        async with self._sessionmaker() as session:
            await apply_tenant_context(session)
            due = (await session.execute(text(_DUE), {"connected": CONNECTED_SECONDS})).all()
        started = 0
        for row in due:
            if not any([await self._live(device) for device in row.devices or ()]):
                continue
            if await self._redis.set(f"forgeops:keeper:{row.id}", "1", nx=True, ex=60):
                task = asyncio.create_task(self._do(row.id, row.read_for, row.made_by))
                self._at_work.add(task)
                task.add_done_callback(self._at_work.discard)
                started += 1
        return started

    async def finish(self) -> None:
        """Wait for what was started. For a test, and for an orderly end."""
        await asyncio.gather(*self._at_work, return_exceptions=True)

    async def _do(self, project_id: uuid.UUID, read_for: str | None, made_by: uuid.UUID | None) -> None:
        try:
            async with self._sessionmaker() as session:
                await apply_tenant_context(session)
                principal = await _user(session, project_id, uuid.UUID(read_for) if read_for else made_by)
                if read_for:
                    if principal is None:
                        await self._note(session, project_id, {}, without=("read_due",))
                        await session.commit()
                    else:
                        await self.read(session, project_id=project_id, principal=principal)
                    return
                if principal is None:
                    raise problem(
                        "github-link-absent",
                        detail="Nobody is known who made this project. Press the button to get it.",
                    )
                project = (
                    (
                        await session.execute(
                            text("SELECT id, path, settings FROM projects WHERE id = :p"), {"p": project_id}
                        )
                    )
                    .mappings()
                    .one()
                )
                await self.fetch(session, project=project, principal=principal)
        except ProblemException as refused:
            logger.info("keeper: %s: %s", project_id, refused.problem.detail)
            if str(refused.problem.type).endswith("device-not-connected"):
                # It went away in this very moment. That says nothing about the project, so it is due again.
                await self._again(project_id, read_for)
            elif not read_for:
                await self._did_not_start(project_id, str(refused.problem.detail or refused.problem.title))
        except Exception as error:  # noqa: BLE001 - one project must not keep the others from being looked at
            logger.warning("keeper: %s failed", project_id, exc_info=True)
            if not read_for:
                await self._did_not_start(project_id, f"something went wrong inside ForgeOps ({type(error).__name__})")
        finally:
            await self._redis.delete(f"forgeops:keeper:{project_id}")

    async def _again(self, project_id: uuid.UUID, read_for: str | None) -> None:
        if read_for:
            async with self._sessionmaker() as session:
                await apply_tenant_context(session)
                await self._note(session, project_id, {"read_due": read_for}, without=("last_read",))
                await session.commit()

    async def _did_not_start(self, project_id: uuid.UUID, why: str) -> None:
        """Without this it would be tried again every few seconds, and the user would see nothing but "waiting"."""
        async with self._sessionmaker() as session:
            await apply_tenant_context(session)
            await self._note(session, project_id, {"clone_state": "clone_failed", "clone_problem": _plain(why)})
            await session.commit()

    async def _note(
        self, session: AsyncSession, project_id: uuid.UUID, kept: Mapping[str, Any], *, without: tuple[str, ...] = ()
    ) -> None:
        await session.execute(
            text(
                "UPDATE projects SET settings = (coalesce(settings, '{}'::jsonb) - CAST(:without AS text[])) "
                "|| CAST(:kept AS jsonb) WHERE id = :p"
            ),
            {"p": project_id, "without": list(without), "kept": json.dumps(dict(kept))},
        )


async def _count(session: AsyncSession, project_id: uuid.UUID, result: Mapping[str, Any]) -> int:
    """How many files the agent says it read, or how many are known when it does not say."""
    told = result.get("files_indexed")
    if isinstance(told, int):
        return told
    known = await session.execute(text("SELECT count(*) FROM file_tree WHERE project_id = :p"), {"p": project_id})
    return int(known.scalar_one())


def _plain(why: str) -> str:
    """Without the names of the program's own parts in front."""
    for own in ("executor: ", "full scan failed: ", "building the scan report: "):
        why = why.replace(own, "")
    return why[:600]


async def _user(session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID | None) -> Principal | None:
    """Whoever asked for it, as they are now. Governance knows no nameless one."""
    row = (
        await session.execute(
            text(
                "SELECT u.id, u.idp_subject, u.email, p.tenant_id FROM users u, projects p "
                "WHERE u.id = :u AND u.is_active AND p.id = :p"
            ),
            {"u": user_id, "p": project_id},
        )
    ).first()
    if row is None:
        return None
    return Principal.for_user(
        user_id=row.id, subject=row.idp_subject, email=row.email, role=UserRole.DEVELOPER, tenant_id=row.tenant_id
    )
