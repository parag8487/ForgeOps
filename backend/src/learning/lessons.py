# SPDX-License-Identifier: Apache-2.0
"""Where lessons are kept, and how a deployment that is over decides about them.

Nothing here may disturb a deployment. Each of the three entrances works in a savepoint of its own and swallows what goes
wrong in it, so the worst that can happen is that nothing is learned.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.lessons import (
    NOTHING,
    Delivered,
    Given,
    Kept,
    Taught,
    concerns,
    follows,
    kind_of,
    said_in,
    says_the_same,
    shows,
    sign_of,
    teaching,
    telling,
    vocabulary,
)
from ..core.plan_store import PlanState, load_plan
from ..core.project_dossier import ProjectDossier, ProjectFile, load_project_dossier
from .reflector import statement_digest

logger = logging.getLogger(__name__)

#: How long a lesson is believed without a deployment that confirms it. Tools change.
GOOD_FOR_DAYS: Final = 180
#: In how many projects a lesson has to be proven before it is offered as a rule.
PROJECTS_FOR_A_RULE: Final = 2
#: How often its failure may come back although it was given.
MAY_COME_BACK: Final = 2

_COUNTS: Final = f"""
SELECT l.id, l.rule, l.terms, l.file_kind, l.sign, l.must_have, l.must_not_have, l.active, l.as_rule, l.created_at,
       count(e.id) FILTER (WHERE e.kind = 'proven') AS proven,
       count(DISTINCT e.project_id) FILTER (WHERE e.kind = 'proven') AS projects,
       count(e.id) FILTER (WHERE e.kind = 'given') AS given,
       count(e.id) FILTER (WHERE e.kind = 'helped') AS helped,
       count(e.id) FILTER (WHERE e.kind = 'came_back') AS came_back,
       count(e.id) FILTER (WHERE e.kind = 'misled') AS misled,
       count(e.id) FILTER (WHERE e.kind = 'objected') AS objected,
       max(e.created_at) FILTER (WHERE e.kind IN ('proven', 'helped')) AS confirmed_at,
       coalesce(max(e.created_at) FILTER (WHERE e.kind IN ('proven', 'helped')), l.created_at)
           < now() - interval '{GOOD_FOR_DAYS} days' AS old
FROM lessons l LEFT JOIN lesson_events e ON e.lesson_id = l.id
WHERE l.tenant_id IS NOT DISTINCT FROM :tenant
GROUP BY l.id
"""


@dataclass(frozen=True, slots=True)
class LessonRow:
    """A lesson with what has happened to it."""

    id: uuid.UUID
    rule: str
    terms: tuple[str, ...]
    file_kind: str
    sign: str
    must_have: str
    must_not_have: str
    active: bool
    as_rule: str
    created_at: datetime
    proven: int
    projects: int
    given: int
    helped: int
    came_back: int
    misled: int
    objected: int
    confirmed_at: datetime | None
    old: bool

    @property
    def state(self) -> str:
        """Why it is given to the engineer, or why not."""
        if not self.active:
            return "switched_off"
        if self.misled and self.misled >= self.projects:
            return "was_wrong"
        if self.came_back >= MAY_COME_BACK and self.came_back > self.helped:
            return "does_not_help"
        return "old" if self.old else "in_use"

    @property
    def rule_state(self) -> str:
        """Whether files are held against it: nothing to look for, not proven enough, offered, agreed, refused, withdrawn."""
        if not (self.must_have or self.must_not_have):
            return "none"
        if self.objected:
            return "withdrawn"
        if self.as_rule:
            return self.as_rule
        return "offered" if self.projects >= PROJECTS_FOR_A_RULE and self.state == "in_use" else "not_yet"


async def lessons_of(session: AsyncSession, *, tenant_id: uuid.UUID | None) -> list[LessonRow]:
    """All lessons of an organisation, the best proven first."""
    rows = (await session.execute(text(_COUNTS), {"tenant": tenant_id})).mappings()
    found = [LessonRow(**{**dict(row), "terms": tuple(row["terms"])}) for row in rows]
    return sorted(found, key=lambda one: (-one.projects, -one.helped, one.came_back, one.created_at))


@asynccontextmanager
async def _undisturbed(session: AsyncSession, what: str) -> AsyncIterator[None]:
    """A savepoint around one step of learning. What breaks in it is undone, logged and forgotten."""
    try:
        async with session.begin_nested():
            yield
    except Exception:  # noqa: BLE001 - a deployment never fails because of what could have been learned from it
        logger.warning("lessons: %s did not work, and nothing depends on it", what, exc_info=True)


async def _note(session: AsyncSession, lesson_id: uuid.UUID, kind: str, plan: PlanState) -> None:
    await session.execute(
        text(
            "INSERT INTO lesson_events (id, lesson_id, kind, project_id, plan_id) VALUES (:id, :lesson, :kind, :project, :plan) "
            "ON CONFLICT (lesson_id, plan_id, kind) DO NOTHING"
        ),
        {"id": uuid.uuid4(), "lesson": lesson_id, "kind": kind, "project": plan.project_id, "plan": plan.id},
    )


async def _given_to(session: AsyncSession, plan: PlanState) -> dict[uuid.UUID, set[str]]:
    """The lessons this plan was written with, and what else happened to each of them in it."""
    rows = await session.execute(text("SELECT lesson_id, kind FROM lesson_events WHERE plan_id = :p"), {"p": plan.id})
    found: dict[uuid.UUID, set[str]] = {}
    for lesson_id, kind in rows:
        found.setdefault(lesson_id, set()).add(kind)
    return {lesson_id: kinds for lesson_id, kinds in found.items() if "given" in kinds}


def _repairs(plan: PlanState, step: Any) -> list[Mapping[str, Any]]:
    """The corrections that were written for this step, oldest first, without the user's own changes."""
    return [
        entry
        for entry in plan.history
        if entry.get("kind") != "improvement"
        and entry.get("corrected_by")
        and (step is None or entry.get("step") in (None, step))
    ]


def _worked(repairs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The repairs that got past their own failure. When a line says too little to tell, only the last one did."""
    found = []
    for n, entry in enumerate(repairs):
        sign, later = sign_of(str(entry.get("log_quote") or "")), repairs[n + 1 :]
        came_back = any(shows(sign, str(one.get("failure") or "")) for one in later)
        if entry.get("sure") != "guess" and not came_back and (telling(sign) or not later):
            found.append(entry)
    return found


def _lesson_in(entry: Mapping[str, Any]) -> Kept | None:
    fields = entry.get("lesson_kept")
    return Kept(**{**fields, "terms": tuple(fields.get("terms") or ())}) if isinstance(fields, Mapping) else None


def _said(rule: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", rule.lower()))


def _words_of(plan: PlanState, written: Mapping[str, str]) -> frozenset[str]:
    """What the project is made of, with the files that were delivered."""
    files = tuple(ProjectFile(path, len(body), "", body) for path, body in written.items())
    return vocabulary(ProjectDossier(name="", files=files), to_aws=_goes_to_aws(plan))


def _goes_to_aws(plan: PlanState) -> bool:
    return any(step.settings.cloud == "aws" for step in plan.delivery)


class Lessons:
    """Satisfies `core.lessons.LessonPort`."""

    async def for_plan(
        self, session: AsyncSession, *, plan: PlanState, dossier: ProjectDossier, writing: bool = False
    ) -> Taught:
        if not plan.lessons:
            return NOTHING
        taught = NOTHING
        async with _undisturbed(session, "reading them"):
            ways = frozenset(step.kind for step in plan.delivery)
            words = vocabulary(dossier, to_aws=_goes_to_aws(plan))
            taught = teaching(
                [
                    Given(
                        id=row.id,
                        rule=row.rule,
                        terms=row.terms,
                        file_kind=row.file_kind,
                        must_have=row.must_have,
                        must_not_have=row.must_not_have,
                        projects=row.projects,
                        agreed=row.rule_state == "agreed",
                    )
                    for row in await lessons_of(session, tenant_id=plan.tenant_id)
                    if row.state == "in_use" and concerns(row.terms, row.file_kind, words=words, ways=ways)
                ]
            )
            if writing:
                for one in taught.lessons:
                    await _note(session, one.id, "given", plan)
        return taught

    async def it_worked(self, session: AsyncSession, delivered: Delivered) -> None:
        """The only moment something is learned: the corrected files were delivered, and it runs."""
        async with _undisturbed(session, f"learning from deployment {delivered.deployment_id}"):
            plan = await self._plan(session, delivered)
            if plan is None or delivered.report.get("destroys"):
                return
            step = await session.scalar(
                text("SELECT delivery->>'title' FROM deployments WHERE id = :id"), {"id": delivered.deployment_id}
            )
            written = await self._written(session, plan)
            given = await _given_to(session, plan)
            misled = ""
            for entry in _worked(_repairs(plan, step)):
                misled += f" {_said(str(entry.get('misled_by') or ''))}"
                if (kept := _lesson_in(entry)) is not None:
                    await _note(session, await self._keep(session, plan, kept, written), "proven", plan)
            for row in await lessons_of(session, tenant_id=plan.tenant_id) if given else ():
                if row.id not in given:
                    continue
                if _said(row.rule) in misled:
                    await _note(session, row.id, "misled", plan)
                elif "came_back" not in given[row.id]:
                    await _note(session, row.id, "helped", plan)
            await self._objections(session, plan, written)

    async def it_failed(self, session: AsyncSession, delivered: Delivered) -> None:
        async with _undisturbed(session, f"looking at failed deployment {delivered.deployment_id}"):
            plan = await self._plan(session, delivered)
            if plan is None or not (given := await _given_to(session, plan)):
                return
            failure = said_in(delivered.report)
            for row in await lessons_of(session, tenant_id=plan.tenant_id):
                if row.id in given and shows(row.sign, failure):
                    await _note(session, row.id, "came_back", plan)

    @staticmethod
    async def _plan(session: AsyncSession, delivered: Delivered) -> PlanState | None:
        plan = await load_plan(session, plan_id=delivered.plan_id) if delivered.plan_id is not None else None
        return plan if plan is not None and plan.project_id == delivered.project_id else None

    @staticmethod
    async def _keep(session: AsyncSession, plan: PlanState, kept: Kept, written: Mapping[str, str]) -> uuid.UUID:
        """Store it, or find the one that says the same or knows the same failure."""
        for row in await lessons_of(session, tenant_id=plan.tenant_id):
            if says_the_same(row, kept) or statement_digest(row.rule) == statement_digest(kept.rule):
                await Lessons._widen(session, plan, row, written)
                return row.id
        after = [body for path, body in written.items() if kind_of(path, body) == kept.file_kind]
        # The words were missing before the repair. Now they have to be there, or they are not what made the difference.
        tried = bool(after) and all(
            follows(body, must_have=kept.must_have, must_not_have=kept.must_not_have) for body in after
        )
        made = await session.execute(
            text(
                "INSERT INTO lessons (id, tenant_id, rule, rule_digest, terms, file_kind, sign, must_have, must_not_have) "
                "VALUES (:id, :tenant, :rule, :digest, CAST(:terms AS jsonb), :kind, :sign, :have, :have_not) "
                "ON CONFLICT (tenant_id, rule_digest) DO UPDATE SET rule_digest = excluded.rule_digest RETURNING id"
            ),
            {
                "id": uuid.uuid4(),
                "tenant": plan.tenant_id,
                "rule": kept.rule,
                "digest": statement_digest(kept.rule),
                "terms": json.dumps(list(kept.terms)),
                "kind": kept.file_kind,
                "sign": kept.sign,
                "have": kept.must_have if tried else "",
                "have_not": kept.must_not_have if tried else "",
            },
        )
        return uuid.UUID(str(made.scalar_one()))

    @staticmethod
    async def _widen(session: AsyncSession, plan: PlanState, row: LessonRow, written: Mapping[str, str]) -> None:
        """It was right in a project without one of the things it was said to need, so it does not need that."""
        words = _words_of(plan, written)
        terms = [one for one in row.terms if one in words]
        if terms and len(terms) < len(row.terms):
            await session.execute(
                text("UPDATE lessons SET terms = CAST(:terms AS jsonb) WHERE id = :id"),
                {"terms": json.dumps(terms), "id": row.id},
            )

    @staticmethod
    async def _written(session: AsyncSession, plan: PlanState) -> dict[str, str]:
        """The files as they were delivered: the project's own, and over them what was written for this plan."""
        dossier = await load_project_dossier(session, project_id=plan.project_id)
        files = dict(dossier.bodies) if dossier is not None else {}
        rows = await session.execute(
            text(
                "SELECT i.file_path, i.new_content FROM change_items i JOIN change_sets c ON c.id = i.change_set_id "
                "JOIN generation_runs r ON r.id = c.generation_run_id WHERE r.plan_id = :p AND c.status = 'applied' "
                "ORDER BY c.created_at, i.ordinal"
            ),
            {"p": plan.id},
        )
        files |= {str(path): str(body) for path, body in rows if body is not None}
        return files

    @staticmethod
    async def _objections(session: AsyncSession, plan: PlanState, written: Mapping[str, str]) -> None:
        """What runs although a rule says that it cannot. One of the two is wrong, and it is not the deployment."""
        words = _words_of(plan, written)
        for row in await lessons_of(session, tenant_id=plan.tenant_id):
            if not (row.must_have or row.must_not_have):
                continue
            if not concerns(row.terms, row.file_kind, words=words, ways=frozenset(s.kind for s in plan.delivery)):
                continue
            own = {f.path for f in plan.files if f.include}
            for path, body in written.items():
                if (
                    path in own
                    and kind_of(path, body) == row.file_kind
                    and follows(body, must_have=row.must_have, must_not_have=row.must_not_have) is False
                ):
                    await _note(session, row.id, "objected", plan)
                    break
