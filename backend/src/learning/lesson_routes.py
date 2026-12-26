# SPDX-License-Identifier: Apache-2.0
"""What ForgeOps has learned from its own repairs, for the people it works for: to read, to switch off, to make a rule of.

Everything belongs to the caller's organisation. A lesson of another one is as absent as one that never existed.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal
from ..auth.principal import Principal
from ..core.db import get_session
from ..core.errors import forbidden_problem, problem
from ..core.lessons import RuleDecisions
from ..core.tenancy import tenant_clause, tenant_params
from .lessons import LessonRow, lessons_of
from .measure import measured

router = APIRouter(prefix="/lessons", tags=["lessons"])

Caller = Annotated[Principal, Depends(require_principal)]
Database = Annotated[AsyncSession, Depends(get_session)]

_WHAT: Final = {
    "dockerfile": "Dockerfile",
    "compose": "Compose file",
    "kubernetes": "Kubernetes manifest",
    "workflow": "workflow",
    "opentofu": "OpenTofu file",
}


class Switch(BaseModel):
    model_config = {"extra": "forbid"}

    active: bool


class RuleDecision(BaseModel):
    model_config = {"extra": "forbid"}

    decision: Literal["agreed", "refused"]


def _in_words(one: LessonRow) -> str:
    """What a file is searched for, so nobody agrees to something they cannot see."""
    if one.rule_state == "none":
        return ""
    parts = [f"contains `{one.must_have}`"] if one.must_have else []
    parts += [f"does not contain `{one.must_not_have}`"] if one.must_not_have else []
    return f"The {_WHAT.get(one.file_kind, 'file')} of a project with {' and '.join(one.terms)} {' and '.join(parts)}."


def _shown(one: LessonRow) -> dict[str, Any]:
    return {
        "id": str(one.id),
        "rule": one.rule,
        "for_projects_with": list(one.terms),
        "file": one.file_kind,
        "state": one.state,
        "active": one.active,
        "proven": one.proven,
        "projects": one.projects,
        "given": one.given,
        "helped": one.helped,
        "came_back": one.came_back,
        "misled": one.misled,
        "rule_state": one.rule_state,
        "rule_in_words": _in_words(one),
        "learned_at": one.created_at.isoformat(),
        "confirmed_at": one.confirmed_at.isoformat() if one.confirmed_at else None,
    }


async def _own(session: AsyncSession, principal: Principal, lesson_id: uuid.UUID) -> LessonRow:
    found = next((one for one in await lessons_of(session, tenant_id=principal.tenant_id) if one.id == lesson_id), None)
    if found is None:
        raise forbidden_problem()
    return found


@router.get("", summary="What was learned from repairs that worked, and whether it helps")
async def read_lessons(principal: Caller, session: Database) -> dict[str, Any]:
    return {
        "lessons": [_shown(one) for one in await lessons_of(session, tenant_id=principal.tenant_id)],
        "measured": await measured(session, tenant_id=principal.tenant_id),
    }


@router.patch("/{lesson_id}", summary="Switch a lesson off or on")
async def switch(lesson_id: uuid.UUID, body: Switch, principal: Caller, session: Database) -> dict[str, Any]:
    """What is switched off stays off, however often it is confirmed."""
    await _own(session, principal, lesson_id)
    await session.execute(
        text(f"UPDATE lessons SET active = :active WHERE id = :id AND {tenant_clause(principal.tenant_id)}"),  # noqa: S608
        {"active": body.active, "id": lesson_id, **tenant_params(principal.tenant_id)},
    )
    return _shown(await _own(session, principal, lesson_id))


@router.delete("/{lesson_id}", summary="Forget a lesson")
async def forget(lesson_id: uuid.UUID, principal: Caller, session: Database) -> dict[str, Any]:
    """It can be learned again. To keep it from being used, switch it off."""
    await _own(session, principal, lesson_id)
    await session.execute(
        text(f"DELETE FROM lessons WHERE id = :id AND {tenant_clause(principal.tenant_id)}"),  # noqa: S608
        {"id": lesson_id, **tenant_params(principal.tenant_id)},
    )
    return {"forgotten": str(lesson_id)}


@router.post("/{lesson_id}/rule", summary="Agree to hold new files against a lesson, or refuse")
async def decide(
    lesson_id: uuid.UUID, body: RuleDecision, request: Request, principal: Caller, session: Database
) -> dict[str, Any]:
    """Only what ForgeOps offers can be agreed to. A rule that was agreed to can be refused at any time."""
    one = await _own(session, principal, lesson_id)
    if one.rule_state not in {"offered", "agreed", "refused"}:
        raise problem("policy-invalid", detail="This lesson is not offered as a rule.")
    await session.execute(
        text(f"UPDATE lessons SET as_rule = :said WHERE id = :id AND {tenant_clause(principal.tenant_id)}"),  # noqa: S608
        {"said": body.decision, "id": lesson_id, **tenant_params(principal.tenant_id)},
    )
    decisions: RuleDecisions = request.app.state.lesson_decisions
    await decisions.decided(session, lesson_id=lesson_id, decision=body.decision, rule=_in_words(one), by=principal)
    return _shown(await _own(session, principal, lesson_id))
