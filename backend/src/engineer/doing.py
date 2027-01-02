# SPDX-License-Identifier: Apache-2.0
"""What one step of a job is made of, and what it may answer.

An ability is a function that looks at how things stand and says what happens next. It is asked again after every call, so
it never has to remember how far it was: what is done already is seen, not assumed.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.agent_presence import connected_sql
from ..core.tenancy import tenant_clause, tenant_params

#: How careful one has to be. `free` goes at once when the user asked for it, `yes` needs one press for the whole job, and
#: `alone` needs a press of its own when its turn comes, whatever was agreed before.
Care = Literal["free", "yes", "alone"]

#: How the vault names each kind of environment.
VAULT: Final = {"development": "dev", "test": "test", "staging": "staging", "production": "prod"}


@dataclass(frozen=True, slots=True)
class Call:
    """One request the user's browser makes, to an endpoint that a page uses too."""

    method: Literal["POST", "PUT", "PATCH", "DELETE", "STREAM"]
    path: str
    body: Any = None
    #: Which fields of the answer are kept, and under which name: `{"id": "run_id"}`. `rule.name` reaches into it.
    keep: Mapping[str, str] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {"method": self.method, "path": self.path, "body": self.body, "keep": dict(self.keep)}


@dataclass(frozen=True, slots=True)
class Spot:
    """A field or button on a page: `testid:…`, `id:…`, `label:…` for the field with that label, `text:…` for a button,
    `now:…` for what is being worked on in a list. Only `open:…` is really pressed: a choice or a button that shows other fields and stores nothing."""

    at: str
    #: What appears in the field. Empty for a button, which is pressed.
    text: str = ""

    def as_json(self) -> dict[str, str]:
        return {"at": self.at, "text": self.text}


@dataclass(frozen=True, slots=True)
class Show:
    """Where the user sees it happen."""

    path: str
    spots: tuple[Spot, ...] = ()


@dataclass(frozen=True, slots=True)
class Now:
    """What happens next."""

    kind: Literal["do", "wait", "user", "ask", "done"]
    say: str = ""
    show: Show | None = None
    calls: tuple[Call, ...] = ()
    #: For `ask`: the words that can be answered, with what stands on their buttons. `key` says which question it is.
    choices: tuple[tuple[str, str], ...] = ()
    #: Several of them can be chosen at once. They come back in one word, with a plus between them.
    many: bool = False
    key: str = ""
    #: For `done`: where the result is.
    link: tuple[str, str] | None = None
    #: The computer has to be connected to this project: the page shows the whole command, with a code it makes itself. The
    #: code never comes here, because it is kept nowhere in the clear.
    pair: Mapping[str, Any] | None = None


class Cannot(Exception):  # noqa: N818 - it reads as what it says
    """It does not work like this. `code` is what a remedy is looked up by."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code, self.detail = code, detail


@dataclass(slots=True)
class Ctx:
    """What an ability can look at."""

    session: AsyncSession
    user_id: uuid.UUID | None
    tenant_id: uuid.UUID | None
    project_id: uuid.UUID | None
    args: Mapping[str, str]
    #: What earlier calls of this step returned, and what the user answered.
    kept: dict[str, Any]
    #: When this step began, as the database tells time.
    began: str = ""
    job_id: str = ""
    step_id: str = ""
    #: What the user said, word for word, without anything that looks like a secret.
    said: str = ""

    # ── what was asked for ──

    def arg(self, name: str) -> str:
        return str(self.args.get(name) or "").strip()

    def names(self, name: str) -> list[str]:
        return [one for one in re.split(r"[,\s]+", self.arg(name)) if one]

    def on(self, name: str = "on") -> bool:
        return self.arg(name).lower() not in {"off", "no", "false", "0"}

    def word(self, key: str) -> str:
        return str((self.kept.get("words") or {}).get(key) or "")

    # ── what there is ──

    async def rows(self, query: str, **values: Any) -> Sequence[Any]:
        return (await self.session.execute(text(query), values)).all()

    async def one(self, query: str, **values: Any) -> Any:
        return next(iter(await self.rows(query, **values)), None)

    @property
    def project(self) -> uuid.UUID:
        if self.project_id is None:
            raise Cannot("no-project", "No project is chosen. Name one, or add one first.")
        return self.project_id

    @property
    def path(self) -> str:
        return f"/projects/{self.project}"

    def part(self, name: str) -> str:
        """One part of the project's page. The others are not on the screen, so nothing in them can be pointed at."""
        return f"{self.path}?part={name}"

    async def named_project(self, name: str = "project") -> Any:
        """The project that was named, or the one the job is about."""
        wanted = self.arg(name)
        columns = "id, name, archived_at, settings, repo_url"
        clause = tenant_clause(self.tenant_id)
        if not wanted:
            return await self.one(f"SELECT {columns} FROM projects WHERE id = :p", p=self.project)  # noqa: S608
        found = await self.rows(
            f"SELECT {columns} FROM projects WHERE {clause} AND (lower(name) = lower(:n) OR id::text = :n) "  # noqa: S608
            "ORDER BY archived_at IS NOT NULL, created_at DESC",
            n=wanted,
            **tenant_params(self.tenant_id),
        )
        if not found:
            raise Cannot("no-such-project", f"There is no project called '{wanted}'.")
        return next((row for row in found if row.id == self.project_id), found[0])

    async def environment(self, name: str = "environment", *, needed: bool = True) -> Any:
        """The environment that was named, or the first one."""
        wanted = self.arg(name)
        found = await self.rows(
            "SELECT id, name, kind, requires_approval FROM environments WHERE project_id = :p ORDER BY position, name",
            p=self.project,
        )
        if wanted:
            same = next((e for e in found if wanted.lower() in {e.name.lower(), e.kind.lower()}), None)
            if same is None and needed:
                raise Cannot("no-such-environment", f"This project has no environment called '{wanted}'.")
            return same
        if not found and needed:
            raise Cannot("no-such-environment", "This project has no environment yet.")
        return found[0] if found else None

    async def agent_connected(self) -> bool:
        return bool(
            await self.one(
                f"SELECT 1 FROM agent_devices WHERE project_id = :p AND {connected_sql()}",  # noqa: S608
                p=self.project,
            )
        )

    # ── the usual course of a step ──

    def once(
        self,
        *calls: Call,
        say: str,
        done: str,
        show: Show | None = None,
        link: tuple[str, str] | None = None,
        again: bool = True,
    ) -> Now:
        """Calls that are made one time. `again=False` when making them twice would be wrong and nothing shows whether they
        were made: then a job that was interrupted in the middle asks."""
        if self.kept.get("did"):
            return Now("done", done, show, link=link)
        if self.kept.get("issued") and not again and self.word("again") != "yes":
            return Now(
                "ask",
                f"I was interrupted in the middle of this: {say.rstrip('.')}. I cannot see whether it happened. Shall I do it once more?",
                choices=(("yes", "Do it once more"), ("skip", "Leave it")),
                key="again",
            )
        return Now("do", say, show, calls)

    async def carried_out(
        self,
        *calls: Call,
        say: str,
        done: str,
        show: Show | None = None,
        link: tuple[str, str] | None = None,
        again: bool = True,
        output: bool = False,
    ) -> Now:
        """The same for what the agent has to carry out: it is done when the agent has done it, not when it was asked to."""
        if not self.kept.get("did"):
            return self.once(*calls, say=say, done=done, show=show, link=link, again=again)
        rows = await self.rows(
            "SELECT status, result FROM change_sets WHERE project_id = :p AND created_by IS NOT DISTINCT FROM CAST(:u AS uuid) "
            "AND created_at >= CAST(CAST(:b AS text) AS timestamptz) ORDER BY created_at",
            p=self.project,
            u=self.user_id,
            b=self.began,
        )
        states = {str(row.status) for row in rows}
        told = [dict(row.result) for row in rows if isinstance(row.result, Mapping)]
        if states & {"rejected", "rejected_by_policy", "blocked", "expired"}:
            raise Cannot("said-no", "A rule or a person has said no to it.")
        if states & {"rolled_back", "conflicted"}:
            why = next((str(one["error"]) for one in told if one.get("error")), "The agent could not do it.")
            raise Cannot("action-failed", f"{why}\n{_said_by(told)}".strip())
        if "pending_approval" in states:
            return Now(
                "user", "This waits for a yes on the approvals page. I go on when it is given.", Show("/approvals")
            )
        if states & {"draft", "validating", "approved", "applying"}:
            if not await self.agent_connected():
                raise Cannot("no-agent", "The agent on your computer is not connected, and it is what does this.")
            return Now("wait", say, show)
        said = _said_by(told) if output else ""
        return Now("done", f"{done}\n\n```\n{said}\n```" if said else done, show, link=link)


def _said_by(told: Sequence[Mapping[str, Any]]) -> str:
    """The end of what a program printed. That is where the reason stands."""
    return "\n".join(str(one.get("output") or "")[-1500:].strip() for one in told).strip()


@dataclass(frozen=True, slots=True)
class Ability:
    """One thing the engineer can do."""

    name: str
    #: For the model: what it does, and when it is the right thing.
    about: str
    run: Callable[[Ctx], Awaitable[Now]]
    #: The words it takes, and what each of them is.
    takes: Mapping[str, str] = field(default_factory=dict)
    must: tuple[str, ...] = ()
    care: Care = "free"
    #: What has to be there before it: `project`, `agent`, `github`, `vercel`, `cloudflare`, `aws`.
    needs: Callable[[Mapping[str, str]], frozenset[str]] = lambda _: frozenset({"project"})
    #: What stands in the list of steps.
    label: Callable[[Mapping[str, str]], str] = lambda _: ""
    #: For `alone`: what it means, so that somebody can decide.
    means: str = ""
    #: A step that changes with its words: more care for some of them.
    careful: Callable[[Mapping[str, str]], Care] | None = None

    def care_for(self, args: Mapping[str, str]) -> Care:
        return self.careful(args) if self.careful else self.care

    def called(self, args: Mapping[str, str]) -> str:
        return self.label(args) or self.name.replace("_", " ").capitalize()


NOTHING: Final[Callable[[Mapping[str, str]], frozenset[str]]] = lambda _: frozenset()  # noqa: E731
PROJECT: Final[Callable[[Mapping[str, str]], frozenset[str]]] = lambda _: frozenset({"project"})  # noqa: E731
AGENT: Final[Callable[[Mapping[str, str]], frozenset[str]]] = lambda _: frozenset({"project", "agent"})  # noqa: E731


def named(args: Mapping[str, str], name: str, otherwise: str) -> str:
    """For a label: 'Portfolio', or what it is called when nobody named it."""
    return f"'{args[name]}'" if args.get(name) else otherwise
