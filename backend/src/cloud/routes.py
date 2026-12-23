# SPDX-License-Identifier: Apache-2.0
"""Connecting a cloud account, and saying where an environment runs.

An account is always reached through the agent of a project, so the addresses that ask AWS something name one. The computer
that agent runs on is the one with the user's login.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit.writer import AuditDraft, AuditWriter
from ..auth.dependencies import require_principal, visible_project
from ..auth.principal import Principal
from ..core.db import get_session
from ..core.errors import ProblemException, problem
from ..governance.chokepoint import (
    AWS_LOOK_OPERATION,
    AWS_PREPARE_OPERATION,
    AWS_SIGN_IN_OPERATION,
    TOOLS_INSTALL_OPERATION,
    TOOLS_OPERATION,
    GovernanceChokepoint,
    Submission,
)
from .accounts import OWN_PROFILE, Account, CloudAccounts, checked_region

router = APIRouter(prefix="/api/v1", tags=["cloud"], dependencies=[Depends(require_principal)])
#: Everything that needs an agent, and so a project.
project_router = APIRouter(
    prefix="/api/v1/projects/{project_id}/cloud",
    tags=["cloud"],
    dependencies=[Depends(require_principal), Depends(visible_project)],
)

#: Every region of an account is asked what is in it, and every price is looked up.
_LOOK_SECONDS = 180.0

Caller = Annotated[Principal, Depends(require_principal)]
Database = Annotated[AsyncSession, Depends(get_session)]


class Login(BaseModel):
    """How the agent signs in. Nothing is stored of a browser sign-in or a profile but its name."""

    kind: Literal["browser", "profile", "key"]
    profile: str | None = Field(default=None, max_length=128, pattern=r"^[A-Za-z0-9_.@/+ -]+$")
    access_key_id: str | None = Field(default=None, min_length=16, max_length=128, pattern=r"^\s*[A-Z0-9]+\s*$")
    secret_access_key: str | None = Field(default=None, min_length=16, max_length=256)
    session_token: str | None = Field(default=None, max_length=4096)
    #: A role to take on after signing in, for an account that belongs to somebody else.
    role_arn: str | None = Field(default=None, max_length=512, pattern=r"^\s*arn:aws[a-z-]*:iam::\d{12}:role/.+$")
    external_id: str | None = Field(default=None, max_length=256)
    region: str | None = Field(default=None, max_length=32)


class AccountChange(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    region: str | None = Field(default=None, max_length=32)


class Preparation(BaseModel):
    #: Have AWS list everything in the account from now on. Without it only what is new or has a tag can be seen.
    show_everything: bool = False


class Place(BaseModel):
    account_id: uuid.UUID
    region: str = Field(max_length=32)


class SignIn(BaseModel):
    region: str | None = Field(default=None, max_length=32)


def _accounts(request: Request) -> CloudAccounts:
    return request.app.state.cloud_accounts  # type: ignore[no-any-return]


def _writer(request: Request) -> AuditWriter:
    return request.app.state.audit_writer  # type: ignore[no-any-return]


def _governance(request: Request) -> GovernanceChokepoint:
    return request.app.state.governance_chokepoint  # type: ignore[no-any-return]


def _as_json(account: Account, *, used_by: list[str] | None = None, whole: bool = False) -> dict[str, Any]:
    seen = account.seen or {}
    return {
        "id": str(account.id),
        "provider": account.provider,
        "name": account.name,
        "kind": account.kind,
        "profile": account.profile,
        "role_arn": account.role_arn,
        "access_key_hint": f"…{account.access_key_id[-4:]}" if account.access_key_id else None,
        "account": account.account,
        "region": account.region,
        "state_bucket": account.state_bucket,
        "state_region": account.state_region,
        # Somebody has deleted it. Nothing can be deployed or taken down until there is one again.
        "state_gone": account.state_gone,
        "who": seen.get("who"),
        "root": bool(seen.get("root")),
        "suggested_region": seen.get("suggested"),
        "regions": seen.get("regions") or [],
        "domains": seen.get("domains") or [],
        "clusters": seen.get("clusters") or [],
        "databases": seen.get("databases") or [],
        "resources_complete": bool(seen.get("resources_complete")),
        "resource_count": len(seen.get("resources") or []),
        "not_allowed": seen.get("not_allowed") or [],
        "may_not": seen.get("may_not") or [],
        "seen_at": account.seen_at,
        "problem": account.problem,
        "created_at": account.created_at,
        **({"used_by": used_by} if used_by is not None else {}),
        **({"resources": seen.get("resources") or [], "prices": seen.get("prices") or []} if whole else {}),
    }


def _submitted(submission: Submission) -> dict[str, Any]:
    return {"change_set_id": str(submission.change_set_id), "status": submission.status}


async def _audit(
    request: Request, session: AsyncSession, principal: Principal, *, action: str, account: uuid.UUID, reason: str
) -> None:
    await _writer(request).append(
        session,
        AuditDraft(
            action=action,
            resource_kind="cloud_account",
            resource_id=str(account),
            reason=reason,
            outcome="allowed",
            actor_kind="user",
            actor_user_id=principal.user_id,
            tenant_id=principal.tenant_id,
        ),
    )


# ── the computer the agent runs on ────────────────────────────────────────────


@project_router.get("/computer", summary="What the agent's computer has for deploying to a cloud")
async def computer(project_id: uuid.UUID, request: Request, principal: Caller, session: Database) -> dict[str, Any]:
    """The AWS logins that are there by name, whether a browser sign-in is possible, OpenTofu, and Docker."""
    found = await _governance(request).read_inventory(
        session, project_id=project_id, principal=principal, operation=TOOLS_OPERATION, args={}, timeout_seconds=90.0
    )
    return dict(found)


@project_router.post("/computer/opentofu", status_code=202, summary="Install OpenTofu for the agent's own use")
async def install_opentofu(
    project_id: uuid.UUID, request: Request, principal: Caller, session: Database
) -> dict[str, Any]:
    submission = await _governance(request).transit_host_action(
        session,
        project_id=project_id,
        principal=principal,
        operation=TOOLS_INSTALL_OPERATION,
        target="OpenTofu",
        args={"tool": "opentofu"},
        environment_name=None,
        environment_requires_approval=False,
        auto_approve=True,
        reason="asked for on the page",
    )
    return _submitted(submission)


@project_router.post("/sign-in", status_code=202, summary="Open the AWS sign-in on the agent's computer")
async def sign_in(
    project_id: uuid.UUID, body: SignIn, request: Request, principal: Caller, session: Database
) -> dict[str, Any]:
    """AWS's own page opens in the browser of the agent's computer. ForgeOps sees neither a password nor what comes back."""
    submission = await _governance(request).transit_host_action(
        session,
        project_id=project_id,
        principal=principal,
        operation=AWS_SIGN_IN_OPERATION,
        target="the AWS sign-in",
        args={"aws": {"profile": OWN_PROFILE, "region": checked_region(body.region) or ""}},
        environment_name=None,
        environment_requires_approval=False,
        auto_approve=True,
        reason="asked for on the page",
    )
    return _submitted(submission)


@project_router.get("/actions/{change_set_id}", summary="How an action on the agent's computer or in the account went")
async def action(project_id: uuid.UUID, change_set_id: uuid.UUID, session: Database) -> dict[str, Any]:
    row = (
        await session.execute(
            text(
                "SELECT status, operation, command_id, result FROM change_sets WHERE id = :id AND project_id = :project"
            ),
            {"id": change_set_id, "project": project_id},
        )
    ).first()
    if row is None:
        raise problem("cloud-absent", detail="There is no such action.")
    return {
        "status": row.status,
        "operation": row.operation,
        "ended": row.status in {"applied", "rolled_back", "blocked", "rejected", "expired"},
        "worked": row.status == "applied",
        "result": row.result,
    }


# ── accounts ──────────────────────────────────────────────────────────────────


@router.get("/cloud/accounts", summary="The cloud accounts you may deploy to")
async def list_accounts(request: Request, principal: Caller, session: Database) -> dict[str, Any]:
    accounts = _accounts(request)
    found = await accounts.visible(session, principal=principal)
    return {
        "accounts": [
            _as_json(one, used_by=await accounts.used_by(session, account_id=one.id)) for one in found if one.account
        ]
    }


@router.get("/cloud/accounts/{account_id}", summary="One account with everything that is in it")
async def read_account(account_id: uuid.UUID, request: Request, principal: Caller, session: Database) -> dict[str, Any]:
    accounts = _accounts(request)
    account = await accounts.read(session, account_id=account_id, principal=principal)
    return _as_json(account, used_by=await accounts.used_by(session, account_id=account_id), whole=True)


async def _look(
    request: Request, session: AsyncSession, principal: Principal, *, project_id: uuid.UUID, account_id: uuid.UUID
) -> dict[str, Any]:
    try:
        seen = await _governance(request).read_inventory(
            session,
            project_id=project_id,
            principal=principal,
            operation=AWS_LOOK_OPERATION,
            args={"account_ref": str(account_id)},
            timeout_seconds=_LOOK_SECONDS,
        )
    except ProblemException as refused:
        if refused.problem.type.endswith("/agent-error"):
            raise problem("cloud-refused", detail=refused.problem.detail) from refused
        raise
    return dict(seen)


@project_router.post("/accounts", status_code=201, summary="Connect a cloud account")
async def connect(
    project_id: uuid.UUID, body: Login, request: Request, principal: Caller, session: Database
) -> dict[str, Any]:
    """Try the login, look at the account, and keep both. A login AWS refuses is not kept."""
    accounts = _accounts(request)
    account_id = await accounts.add(session, principal=principal, **body.model_dump())
    await session.commit()
    try:
        await accounts.remember(
            session,
            account_id=account_id,
            seen=await _look(request, session, principal, project_id=project_id, account_id=account_id),
        )
        await _audit(
            request,
            session,
            principal,
            action="cloud_account_connected",
            account=account_id,
            reason=f"connected with a {body.kind} login",
        )
        await session.commit()
    except Exception:
        await session.rollback()
        await accounts.remove(session, account_id=account_id)
        await session.commit()
        raise
    return _as_json(await accounts.read(session, account_id=account_id, principal=principal), whole=True)


@project_router.post("/accounts/{account_id}/look", summary="Look at an account again")
async def look_again(
    project_id: uuid.UUID, account_id: uuid.UUID, request: Request, principal: Caller, session: Database
) -> dict[str, Any]:
    accounts = _accounts(request)
    await accounts.read(session, account_id=account_id, principal=principal)
    try:
        seen = await _look(request, session, principal, project_id=project_id, account_id=account_id)
    except ProblemException as refused:
        await session.rollback()
        await accounts.failed(session, account_id=account_id, why=refused.problem.detail or refused.problem.title)
        await session.commit()
        raise
    await accounts.remember(session, account_id=account_id, seen=seen)
    await session.commit()
    return _as_json(await accounts.read(session, account_id=account_id, principal=principal), whole=True)


@router.patch("/cloud/accounts/{account_id}", summary="Rename an account or change its usual region")
async def change_account(
    account_id: uuid.UUID, body: AccountChange, request: Request, principal: Caller, session: Database
) -> dict[str, Any]:
    accounts = _accounts(request)
    await accounts.read(session, account_id=account_id, principal=principal)
    await accounts.change(session, account_id=account_id, name=body.name, region=body.region)
    await session.commit()
    return _as_json(await accounts.read(session, account_id=account_id, principal=principal))


@project_router.post("/accounts/{account_id}/prepare", status_code=202, summary="Make the bucket for the state")
async def prepare(
    project_id: uuid.UUID,
    account_id: uuid.UUID,
    body: Preparation,
    request: Request,
    principal: Caller,
    session: Database,
) -> dict[str, Any]:
    """One private bucket, in which OpenTofu remembers what it has made. It is all ForgeOps needs in an account for itself."""
    account = await _accounts(request).read(session, account_id=account_id, principal=principal)
    if not account.region:
        raise problem("cloud-invalid", detail="Choose the region first.")
    submission = await _governance(request).transit_host_action(
        session,
        project_id=project_id,
        principal=principal,
        operation=AWS_PREPARE_OPERATION,
        target=f"the AWS account {account.account}",
        args={"account_ref": str(account_id), "show_everything": body.show_everything},
        environment_name=None,
        environment_requires_approval=False,
        auto_approve=True,
        reason="asked for on the page",
    )
    return _submitted(submission)


@router.delete("/cloud/accounts/{account_id}", status_code=204, summary="Forget an account")
async def disconnect(
    account_id: uuid.UUID,
    request: Request,
    principal: Caller,
    session: Database,
    even_if_used: Annotated[bool, Query()] = False,
) -> None:
    """Forget the login. Nothing in the account is changed, so what runs there goes on running, and costing."""
    accounts = _accounts(request)
    account = await accounts.read(session, account_id=account_id, principal=principal)
    used = await accounts.used_by(session, account_id=account_id)
    if used and not even_if_used:
        raise problem(
            "cloud-invalid",
            detail=f"{', '.join(used)} run in this account. Take them down first, or ForgeOps can neither show nor change them any more.",
        )
    await accounts.remove(session, account_id=account_id)
    await _audit(
        request,
        session,
        principal,
        action="cloud_account_disconnected",
        account=account_id,
        reason=f"forgot the AWS account {account.account}",
    )
    await session.commit()


# ── where an environment runs ─────────────────────────────────────────────────


@project_router.get("/places", summary="Which account and region each environment runs in")
async def places(project_id: uuid.UUID, session: Database) -> dict[str, Any]:
    rows = await session.execute(
        text(
            "SELECT e.id, e.name, e.cloud_account_id, coalesce(e.cloud_region, a.region) AS region, a.name AS account_name, a.account "
            "FROM environments e LEFT JOIN cloud_accounts a ON a.id = e.cloud_account_id WHERE e.project_id = :p ORDER BY e.position"
        ),
        {"p": project_id},
    )
    return {
        "environments": [
            {
                "id": str(row.id),
                "name": row.name,
                "account_id": str(row.cloud_account_id) if row.cloud_account_id else None,
                "account_name": row.account_name,
                "account": row.account,
                "region": row.region if row.cloud_account_id else None,
            }
            for row in rows
        ]
    }


@project_router.put("/places/{environment_id}", summary="Say in which account and region an environment runs")
async def choose_place(
    project_id: uuid.UUID,
    environment_id: uuid.UUID,
    body: Place,
    request: Request,
    principal: Caller,
    session: Database,
) -> dict[str, Any]:
    accounts = _accounts(request)
    await accounts.read(session, account_id=body.account_id, principal=principal)
    known = await session.execute(
        text("SELECT 1 FROM environments WHERE id = :e AND project_id = :p"), {"e": environment_id, "p": project_id}
    )
    if known.first() is None:
        raise problem("environment-absent", detail="There is no such environment in this project.")
    await accounts.place(session, environment_id=environment_id, account_id=body.account_id, region=body.region)
    await session.commit()
    return await places(project_id, session)
