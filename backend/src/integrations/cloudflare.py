# SPDX-License-Identifier: Apache-2.0
"""A Cloudflare account, for publishing websites on Cloudflare Pages.

The token is made by the user at Cloudflare and may do one thing, edit Pages. It is sealed here, never shown again, and
leaves the server only inside the signed command that publishes a site.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Annotated, Any, Final

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit.writer import AuditDraft, AuditWriter
from ..auth.dependencies import require_principal
from ..auth.principal import Principal
from ..core.db import get_session
from ..core.errors import problem
from .github_link import derive_link_key, seal_token, unseal_token

API: Final = "https://api.cloudflare.com/client/v4"
_ACCOUNT: Final = re.compile(r"^[0-9a-f]{32}$")

router = APIRouter(
    prefix="/api/v1/integrations/cloudflare", tags=["integrations"], dependencies=[Depends(require_principal)]
)
Caller = Annotated[Principal, Depends(require_principal)]
Database = Annotated[AsyncSession, Depends(get_session)]


class CloudflareStatus(BaseModel):
    connected: bool = False
    account: str | None = None
    token_hint: str | None = None


class CloudflareToken(BaseModel):
    token: str = Field(min_length=20, max_length=400)
    #: Needed only when the token may see more than one account, or none by name.
    account_id: str = Field(default="", max_length=64)


def _ref(user_id: uuid.UUID | None) -> str:
    return f"cloudflare:{user_id}"


@router.get("", response_model=CloudflareStatus, summary="Whether a Cloudflare account is connected")
async def status(principal: Caller, session: Database) -> CloudflareStatus:
    row = (
        await session.execute(
            text("SELECT value_hint, last_test_detail FROM provider_credentials WHERE key_ref = :r"),
            {"r": _ref(principal.user_id)},
        )
    ).first()
    if row is None:
        return CloudflareStatus()
    return CloudflareStatus(connected=True, account=row.last_test_detail, token_hint=row.value_hint)


async def _ask(client: httpx.AsyncClient, path: str) -> dict[str, Any]:
    try:
        answer = await client.get(f"{API}{path}")
    except httpx.HTTPError as error:
        raise problem(
            "dependency-unavailable", detail=f"Cloudflare could not be reached: {type(error).__name__}"
        ) from error
    try:
        body = answer.json()
    except ValueError:
        body = {}
    if answer.is_success and body.get("success"):
        return dict(body)
    said = "; ".join(str(e.get("message")) for e in body.get("errors") or []) or f"HTTP {answer.status_code}"
    raise problem(
        "cloud-refused",
        detail=f"Cloudflare did not accept this token: {said[:300]}. Make one with the permission 'Account, Cloudflare Pages, "
        "Edit' at dash.cloudflare.com/profile/api-tokens.",
    )


@router.put("/token", response_model=CloudflareStatus, summary="Connect a Cloudflare account")
async def connect(body: CloudflareToken, request: Request, principal: Caller, session: Database) -> CloudflareStatus:
    """Try the token, find its account, and see that it may work with Pages. One that may not is not kept."""
    token, wanted = body.token.strip(), body.account_id.strip().lower()
    if wanted and not _ACCOUNT.match(wanted):
        raise problem(
            "cloud-invalid",
            detail="An account id at Cloudflare has 32 letters and digits. It is in the address of the dashboard.",
        )
    async with httpx.AsyncClient(
        headers={"Authorization": " ".join(("Bearer", token))},
        timeout=httpx.Timeout(20.0),
        transport=getattr(request.app.state, "cloudflare_transport", None),
    ) as client:
        accounts = {
            str(a["id"]): str(a.get("name") or a["id"]) for a in (await _ask(client, "/accounts")).get("result") or []
        }
        if wanted:
            account = wanted
        elif len(accounts) == 1:
            account = next(iter(accounts))
        else:
            many = "belongs to several accounts" if accounts else "does not say which account it belongs to"
            raise problem(
                "cloud-invalid",
                detail=f"This token {many}. Enter the account id too. It is in the address of the Cloudflare dashboard.",
            )
        await _ask(client, f"/accounts/{account}/pages/projects")
    name = accounts.get(account, account)
    key = derive_link_key(request.app.state.settings.envelope_pepper.get_secret_value())
    sealed = seal_token(json.dumps({"token": token, "account_id": account}), user_id=_known(principal), key=key)
    await session.execute(
        text(
            "INSERT INTO provider_credentials (key_ref, encrypted_value, value_length, value_hint, last_tested_at, last_test_ok, "
            "last_test_detail, updated_by, created_at, updated_at) VALUES (:r, :v, :n, :h, now(), true, :d, :u, now(), now()) "
            "ON CONFLICT (key_ref) DO UPDATE SET encrypted_value = EXCLUDED.encrypted_value, value_length = EXCLUDED.value_length, "
            "value_hint = EXCLUDED.value_hint, last_tested_at = now(), last_test_ok = true, "
            "last_test_detail = EXCLUDED.last_test_detail, updated_by = EXCLUDED.updated_by, updated_at = now()"
        ),
        {
            "r": _ref(principal.user_id),
            "v": sealed,
            "n": len(token),
            "h": token[-4:],
            "d": name[:200],
            "u": principal.user_id,
        },
    )
    await _record(request, session, principal, "cloudflare_account_linked", f"connected the Cloudflare account {name}")
    await session.commit()
    return CloudflareStatus(connected=True, account=name, token_hint=token[-4:])


@router.delete("", response_model=CloudflareStatus, summary="Forget the Cloudflare account")
async def disconnect(request: Request, principal: Caller, session: Database) -> CloudflareStatus:
    await session.execute(text("DELETE FROM provider_credentials WHERE key_ref = :r"), {"r": _ref(principal.user_id)})
    await _record(request, session, principal, "cloudflare_account_unlinked", "forgot the Cloudflare account")
    await session.commit()
    return CloudflareStatus()


def _known(principal: Principal) -> uuid.UUID:
    if principal.user_id is None:
        raise problem("cloud-invalid", detail="A Cloudflare account belongs to a person, and nobody is signed in.")
    return principal.user_id


def _writer(request: Request) -> AuditWriter:
    """The composed audit writer. A change that cannot be recorded is not made."""
    return request.app.state.audit_writer  # type: ignore[no-any-return]


async def _record(request: Request, session: AsyncSession, principal: Principal, action: str, reason: str) -> None:
    await _writer(request).append(
        session,
        AuditDraft(
            action=action,
            resource_kind="cloudflare_account_link",
            resource_id=str(principal.user_id),
            reason=reason,
            outcome="allowed",
            actor_kind="user",
            actor_user_id=principal.user_id,
            tenant_id=principal.tenant_id,
        ),
    )


class CloudflareLogins:
    """What a delivery to Cloudflare signs in with (`governance.chokepoint.PlatformLogins`): the account of whoever asked
    for the deployment, looked up when its command is signed."""

    def __init__(self, *, pepper: str) -> None:
        self._key = derive_link_key(pepper)

    async def __call__(self, session: AsyncSession, *, deployment_id: str) -> dict[str, str] | None:
        row = (
            await session.execute(
                text(
                    "SELECT d.requested_by AS user_id, c.encrypted_value FROM deployments d JOIN provider_credentials c "
                    "ON c.key_ref = 'cloudflare:' || d.requested_by::text WHERE d.id = CAST(:d AS uuid)"
                ),
                {"d": deployment_id},
            )
        ).first()
        if row is None:
            return None
        return dict(json.loads(unseal_token(bytes(row.encrypted_value), user_id=row.user_id, key=self._key)))
