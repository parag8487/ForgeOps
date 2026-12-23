# SPDX-License-Identifier: Apache-2.0
"""The vault: store, replace and delete a project's secrets. A value goes in here and never comes out."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit.writer import AuditDraft, AuditWriter
from ..auth.dependencies import require_principal
from ..auth.principal import Principal
from ..core.db import get_session
from ..core.tenancy import load_visible_project
from .dependencies import get_secret_store
from .models import Secret
from .store import SecretStore

router = APIRouter(prefix="/api/v1/secrets", tags=["secrets"])

Session = Annotated[AsyncSession, Depends(get_session)]
Caller = Annotated[Principal, Depends(require_principal)]
Store = Annotated[SecretStore, Depends(get_secret_store)]


class SecretCreate(BaseModel):
    project_id: uuid.UUID
    environment: Literal["dev", "test", "staging", "prod"]
    key: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*$", max_length=255, description="The variable's name.")
    value: str = Field(min_length=1)


class SecretUpdate(BaseModel):
    value: str = Field(min_length=1)


class SecretResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    environment: str
    key: str
    infisical_path: str | None
    is_local: bool


def _shown(secret: Secret) -> SecretResponse:
    return SecretResponse(
        id=secret.id,
        project_id=secret.project_id,
        environment=secret.environment,
        key=secret.key,
        infisical_path=secret.infisical_path,
        is_local=secret.encrypted_value is not None,
    )


def _writer(request: Request) -> AuditWriter:
    """The composed audit writer. A change that cannot be recorded is not made."""
    return request.app.state.audit_writer  # type: ignore[no-any-return]


async def _record(request: Request, session: AsyncSession, caller: Principal, action: str, secret: Secret) -> None:
    """Who changed which secret. Its name, never its value."""
    await _writer(request).append(
        session,
        AuditDraft(
            actor_user_id=caller.user_id,
            actor_kind=caller.kind,
            tenant_id=caller.tenant_id,
            project_id=secret.project_id,
            action=f"secret.{action}",
            outcome="allowed",
            resource_kind="secret",
            resource_id=str(secret.id),
            reason=f"{action} {secret.key!r} for {secret.environment}",
            after_state={
                "key": secret.key,
                "environment": secret.environment,
                "project_id": str(secret.project_id),
            },
        ),
    )


async def _visible(session: AsyncSession, caller: Principal, secret_id: uuid.UUID) -> Secret:
    secret = (await session.execute(select(Secret).where(Secret.id == secret_id))).scalar_one_or_none()
    if secret is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Secret not found")
    await load_visible_project(session, project_id=secret.project_id, tenant_id=caller.tenant_id)
    return secret


@router.post("", response_model=SecretResponse, summary="Store a secret, or replace its value")
async def create_secret(
    payload: SecretCreate, request: Request, caller: Caller, session: Session, store: Store
) -> SecretResponse:
    await load_visible_project(session, project_id=payload.project_id, tenant_id=caller.tenant_id)
    place = {"project_id": payload.project_id, "environment": payload.environment, "key": payload.key}
    secret = (await session.execute(select(Secret).filter_by(**place))).scalar_one_or_none()
    action = "stored" if secret is None else "replaced"
    if secret is None:
        secret = Secret(**place, tenant_id=caller.tenant_id)
    await store.set_value(secret, payload.value)
    session.add(secret)
    await session.flush()
    await _record(request, session, caller, action, secret)
    await session.commit()
    await session.refresh(secret)
    return _shown(secret)


@router.get("", response_model=list[SecretResponse], summary="A project's secrets, without their values")
async def list_secrets(
    project_id: uuid.UUID, caller: Caller, session: Session, environment: str | None = None
) -> list[SecretResponse]:
    await load_visible_project(session, project_id=project_id, tenant_id=caller.tenant_id)
    query = select(Secret).where(Secret.project_id == project_id).order_by(Secret.environment, Secret.key)  # type: ignore[arg-type]
    if environment:
        query = query.where(Secret.environment == environment)
    return [_shown(secret) for secret in (await session.execute(query)).scalars()]


@router.patch("/{secret_id}", response_model=SecretResponse, summary="Replace a secret's value")
async def update_secret(
    secret_id: uuid.UUID, payload: SecretUpdate, request: Request, caller: Caller, session: Session, store: Store
) -> SecretResponse:
    secret = await _visible(session, caller, secret_id)
    await store.set_value(secret, payload.value)
    await _record(request, session, caller, "replaced", secret)
    await session.commit()
    await session.refresh(secret)
    return _shown(secret)


@router.delete("/{secret_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a secret")
async def delete_secret(secret_id: uuid.UUID, request: Request, caller: Caller, session: Session) -> None:
    """Delete the secret here. One that is kept in Infisical stays there, because something else may be using it."""
    secret = await _visible(session, caller, secret_id)
    await _record(request, session, caller, "deleted", secret)
    await session.delete(secret)
    await session.commit()
