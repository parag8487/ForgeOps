# SPDX-License-Identifier: Apache-2.0
"""Hand a connected computer over to another project, with one click.

An agent serves one project, because its certificate is for one. Going on with another project meant copying a new command into
a terminal each time. Here the server makes the code, and hands it to the agent over the connection that is there. The agent
decides on its computer whether it takes the folder, and pairs with the code as if somebody had pasted it.

Only the person who connected a computer can hand it over: it is their computer and their folder.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal, require_role
from ..auth.models import UserRole
from ..auth.principal import Principal
from ..core.agent_presence import computer_in_use
from ..core.db import get_session
from ..core.errors import problem
from ..core.folders import unfit
from ..core.tenancy import load_visible_project
from ..governance.chokepoint import PROJECT_SERVE_OPERATION

router = APIRouter(prefix="/api/v1/projects", tags=["agents"])

#: The exchange and a check of the folder. Nobody waits longer for a button.
_PATIENCE: Final = 40.0


class ComputerInUse(BaseModel):
    """The caller's computer that is connected, and works for another project at the moment."""

    device_id: uuid.UUID
    project_id: uuid.UUID
    project_name: str
    platform: str
    #: A deployment of that project runs on it, so it cannot be handed over now.
    busy: bool


class ComputerPage(BaseModel):
    computer: ComputerInUse | None


class TakeOverRequest(BaseModel):
    model_config = {"extra": "forbid"}

    device_id: uuid.UUID


@router.get(
    "/{project_id}/computer", response_model=ComputerPage, summary="Your computer that works for another project"
)
async def get_computer(
    project_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ComputerPage:
    await load_visible_project(session, project_id=project_id, tenant_id=principal.tenant_id)
    found = await computer_in_use(session, user_id=principal.user_id, project_id=project_id)
    return ComputerPage(computer=ComputerInUse(**found) if found else None)


@router.post(
    "/{project_id}/computer",
    response_model=ComputerPage,
    summary="Let your connected computer work for this project from now on",
    dependencies=[Depends(require_role(UserRole.ADMIN, UserRole.DEVELOPER))],
)
async def take_over(
    project_id: uuid.UUID,
    body: TakeOverRequest,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ComputerPage:
    """The answer comes when the agent has the new credential. It is connected again a moment later."""
    project: Any = await load_visible_project(session, project_id=project_id, tenant_id=principal.tenant_id)
    found = await computer_in_use(session, user_id=principal.user_id, project_id=project_id)
    if found is None or found["device_id"] != body.device_id:
        raise problem(
            "device-not-connected", detail="That computer is not connected any more, or works for this project already."
        )
    if found["busy"]:
        raise problem(
            "autonomous-run-conflict",
            detail=f"A deployment of {found['project_name']} runs on your computer. Try again when it is done.",
        )
    folder = str(project["path"] or "")
    if why := unfit(folder):
        raise problem("environment-invalid", detail=why)

    devices: Any = request.app.state.device_service
    issued = await devices.issue_pairing_code(session, project_id=project_id, actor=principal)
    # The agent exchanges the code while this request waits for it, so the code has to be there for everybody by now.
    await session.commit()
    await request.app.state.governance_chokepoint.read_inventory(
        session,
        project_id=found["project_id"],
        principal=principal,
        operation=PROJECT_SERVE_OPERATION,
        args={"project_id": str(project_id), "folder": folder, "pairing_code": issued.code},
        timeout_seconds=_PATIENCE,
    )
    # Its certificate for the earlier project is of no use any more, and what is of no use must not stay valid.
    await devices.revoke(
        session, device_id=body.device_id, actor=principal, reason=f"handed over to the project {project['name']}"
    )
    await session.commit()
    return ComputerPage(computer=None)


__all__ = ["router"]
