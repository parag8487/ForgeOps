# SPDX-License-Identifier: Apache-2.0
"""Where the files of a project are: still on GitHub, on their way, on the user's computer, or gone from there.

Every page, the engineer and the caretaker ask here. Before, only one panel knew that a project still had to be copied. The
deploy page offered to read a folder that did not exist, and the engineer guessed why there was no score.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

#: How long after its last sign of life an agent still counts as connected. It gives one every 15 seconds.
CONNECTED_SECONDS: Final = 45
#: A reading that began longer ago was cut short, by a restart for example.
READING_SECONDS: Final = 900
#: What the agent says when the folder is not there. See `ErrFolderMissing` in agent/internal/app.
FOLDER_MISSING: Final = "does not exist on this computer"

WAITING, APPROVAL, COPYING, FAILED = "waiting", "approval", "copying", "failed"
READING, GONE, UNREAD, EMPTY, HERE = "reading", "gone", "unread", "empty", "here"


@dataclass(frozen=True, slots=True)
class ProjectSource:
    state: str
    folder: str
    #: `owner/name` on GitHub, when the project was made from there.
    repository: str = ""
    agent_connected: bool = False
    files: int = 0
    #: Why it is not here, or why nothing was found, in the agent's own words.
    problem: str = ""
    #: The folder the agent works in, when it said so. It reads that one and no other.
    agent_folder: str = ""

    @property
    def can_fetch(self) -> bool:
        """Whether ForgeOps can bring the files here itself."""
        return bool(self.repository) and self.state in (WAITING, FAILED, GONE, EMPTY)

    @property
    def busy(self) -> bool:
        return self.state in (COPYING, READING)

    @property
    def elsewhere(self) -> bool:
        """The agent was started for another folder than the one the project is in."""
        return bool(self.agent_folder) and _same(self.agent_folder) != _same(self.folder)

    def text(self) -> str:
        """For the engineer: what is so, what follows from it, and what must not be said."""
        why = f" The reason: {self.problem}" if self.problem else ""
        here = (
            "The agent is connected."
            if self.agent_connected
            else "The agent is NOT connected, so it has to be started first."
        )
        button = "The button 'Get and read the project' on the deploy page and on the readiness page does it."
        told = {
            WAITING: f"NOT on the user's computer yet. It is still on GitHub ({self.repository}), {self.folder} has not been made, "
            f"and nobody has read a single file. ForgeOps copies and reads it by itself once the agent is connected. {here} {button}",
            APPROVAL: f"NOT on the user's computer yet. Copying it from GitHub ({self.repository}) waits for a yes on the approvals "
            "page, because a rule asks for one.",
            COPYING: f"being copied from GitHub ({self.repository}) to {self.folder} right now. It is read by itself afterwards.",
            FAILED: f"NOT on the user's computer. Copying it from GitHub ({self.repository}) to {self.folder} did not work.{why} {here} "
            "They can try again with the same button after the reason is dealt with.",
            READING: "on the user's computer, and the agent is reading it right now. The score comes when that has ended.",
            GONE: f"NOT where it was: {self.folder} does not exist on the user's computer any more. "
            + (
                f"{button} {here}"
                if self.repository
                else "They have to put it back, or make the project anew with its real folder."
            ),
            UNREAD: f"expected in {self.folder}, and nobody has read it yet. {here} {button}",
            EMPTY: f"read, and NOT ONE file was found in {self.agent_folder or self.folder}.{why}"
            + (
                f" The agent works in {self.agent_folder}, and the project is in {self.folder}."
                if self.elsewhere
                else ""
            ),
            HERE: f"on the user's computer in {self.folder}. {self.files} files were read."
            + (f" Reading it again did not work, so this may be out of date.{why}" if why else ""),
        }[self.state]
        rule = (
            ""
            if self.state == HERE
            else " This was looked up a moment ago. Whatever the user or you said before about a scan or a copy, it is as it stands "
            "here: do not say that the project was scanned or copied, and do not guess at what is in it."
        )
        return f"Where the project's files are: {told}{rule}"

    def for_people(self) -> str:
        """Why nothing can be planned yet, and what to do."""
        why = f" {self.problem[:1].upper()}{self.problem[1:]}." if self.problem else ""
        start = "" if self.agent_connected else " Start the ForgeOps agent on your computer first."
        return {
            WAITING: "The project is still on GitHub. "
            + ("It" if self.agent_connected else "Start the ForgeOps agent on your computer, and it")
            + " is copied to your computer and read by itself.",
            APPROVAL: "Copying the project to your computer waits for a yes on the approvals page.",
            COPYING: "The project is being copied to your computer right now. It is read by itself afterwards.",
            FAILED: f"The project could not be copied to your computer.{why}",
            READING: "The project is being read right now. Try again when that has ended.",
            GONE: f"The folder {self.folder} does not exist on your computer any more.",
            UNREAD: f"The project has not been read yet.{start}",
            EMPTY: f"No files were found in {self.agent_folder or self.folder}.",
            HERE: "The project was read, but it has no score yet. Read it again.",
        }[self.state]

    def as_json(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "folder": self.folder,
            "repository": self.repository,
            "agent_connected": self.agent_connected,
            "agent_folder": self.agent_folder if self.elsewhere else "",
            "files": self.files,
            "problem": self.problem,
            "can_fetch": self.can_fetch,
            "busy": self.busy,
        }


def _same(folder: str) -> str:
    return folder.replace("\\", "/").rstrip("/").casefold()


def _recent(moment: Any, seconds: int) -> bool:
    try:
        when = datetime.fromisoformat(str(moment))
    except ValueError:
        return False
    return (datetime.now(UTC) - (when if when.tzinfo else when.replace(tzinfo=UTC))).total_seconds() < seconds


async def project_source(session: AsyncSession, project_id: uuid.UUID) -> ProjectSource | None:
    """What is known now. None when there is no such project."""
    row = (
        (
            await session.execute(
                text(
                    "SELECT p.path, p.settings, (SELECT count(*) FROM file_tree f WHERE f.project_id = p.id) AS files, "
                    "EXISTS (SELECT 1 FROM agent_devices a WHERE a.project_id = p.id AND a.status = 'active' "
                    "AND a.last_seen > now() - make_interval(secs => :connected)) AS connected, "
                    "(SELECT c.status FROM change_sets c WHERE c.project_id = p.id AND c.operation = 'repository.clone' "
                    "ORDER BY c.created_at DESC LIMIT 1) AS copy FROM projects p WHERE p.id = :p"
                ),
                {"p": project_id, "connected": CONNECTED_SECONDS},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    settings = row["settings"]
    if isinstance(settings, str):
        settings = json.loads(settings)
    return _judge(settings if isinstance(settings, Mapping) else {}, row)


def _judge(settings: Mapping[str, Any], row: Mapping[str, Any]) -> ProjectSource:
    raw = settings.get("last_read")
    last: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    copy, wanted, files = str(row["copy"] or ""), str(settings.get("clone_state") or ""), int(row["files"] or 0)
    problem = str(last.get("problem") or "")
    if wanted and copy in ("validating", "applying"):
        state, problem = COPYING, ""
    elif wanted and copy == "pending_approval":
        state, problem = APPROVAL, ""
    elif settings.get("read_due") or _recent(settings.get("reading_since"), READING_SECONDS):
        state, problem = READING if row["connected"] else UNREAD, ""
    elif last.get("gone"):
        state = GONE
    elif files:
        state = HERE
    elif wanted:
        failed = wanted == "clone_failed" or copy in ("rejected", "rolled_back")
        state = FAILED if failed else WAITING
        problem = str(settings.get("clone_problem") or "") if failed else ""
        if copy == "rejected" and not problem:
            problem = "somebody said no to it on the approvals page"
    else:
        state = EMPTY if last else UNREAD
    return ProjectSource(
        state=state,
        folder=str(row["path"] or ""),
        repository=str(settings.get("repo_full_name") or ""),
        agent_connected=bool(row["connected"]),
        files=files,
        problem=problem,
        agent_folder=str(last.get("folder") or ""),
    )
