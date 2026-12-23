# SPDX-License-Identifier: Apache-2.0
"""Argo CD: asking for a sync, and hearing that a repository changed. Phase 2 §2.7.

`POST /projects/{id}/argocd/sync` changes something, and passes governance like every other action of the agent.

`POST /argocd/webhook` does not. Syncing whenever a repository changes would let an HTTP request deploy to production,
so it records the change and says that an application is out of date; a person syncs it through the route above. Its
signature is checked all the same, because anybody could otherwise fill the history of a repository that is not theirs.

The files Argo CD works from are written by the engineer for the project they belong to, like every other file.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal, visible_project
from ..auth.permissions import may_do_it
from ..auth.principal import Principal
from ..core.config import get_settings
from ..core.db import get_session
from ..core.errors import problem
from ..governance.chokepoint import ARGO_APP_OPERATION

router = APIRouter(tags=["argocd"])


class SyncRequest(BaseModel):
    action: Literal["sync", "refresh", "wait"]
    app: str = Field(min_length=1, max_length=253)
    server: str | None = None
    reason: str | None = None


class SyncAccepted(BaseModel):
    change_set_id: str
    status: str
    outcome: str


class WebhookAccepted(BaseModel):
    recorded: bool
    detail: str


@router.post(
    "/projects/{project_id}/argocd/sync",
    dependencies=[Depends(may_do_it), Depends(visible_project)],
    status_code=202,
    summary="Sync one ArgoCD Application",
)
async def sync_application(
    project_id: uuid.UUID,
    body: SyncRequest,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> SyncAccepted:
    """202: the answer is a governance decision, not the sync's outcome."""
    submission = await request.app.state.governance_chokepoint.transit_host_action(
        session,
        project_id=project_id,
        principal=principal,
        operation=ARGO_APP_OPERATION,
        target=body.app,
        args={
            "action": body.action,
            "app": body.app,
            **({"server": body.server} if body.server else {}),
        },
        environment_name=None,
        environment_requires_approval=False,
        reason=body.reason or f"{body.action} ArgoCD application {body.app}",
    )
    return SyncAccepted(
        change_set_id=str(submission.change_set_id),
        status=submission.status,
        outcome=submission.outcome,
    )


@router.post("/argocd/webhook", status_code=202, summary="Record a repository change (does NOT sync)")
async def argocd_webhook(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    x_hub_signature_256: Annotated[str | None, Header()] = None,
) -> WebhookAccepted:
    """Record that a repository changed. DOES NOT SYNC — see the module docstring for why.

    PUBLIC BY NECESSITY and therefore signed. It is in `PUBLIC_ROUTES` because a git forge cannot hold a
    user session, and the HMAC is what authenticates it: without one, anybody who can reach the endpoint
    could write rows and raise notifications naming somebody else's repository.
    """
    settings = get_settings()
    secret = getattr(settings, "argocd_webhook_login_secret", "") or ""
    raw = await request.body()

    if not secret:
        # NOT a soft failure. A deployment that exposed this endpoint with no secret configured would accept
        # any payload, so it refuses everything until one is set — absent capability rather than open door.
        raise problem(
            "argocd-webhook-unconfigured",
            detail=(
                "no ArgoCD webhook secret is configured, so no payload can be authenticated. Set "
                "ARGOCD_WEBHOOK_LOGIN_SECRET; until then this endpoint accepts nothing rather than "
                "accepting anything."
            ),
        )
    if not _signature_matches(secret, raw, x_hub_signature_256):
        # 403 and non-disclosing, like every other authorisation failure here: the message says the
        # signature did not match and nothing about what was expected.
        raise problem("forbidden", detail="the webhook signature did not match")

    payload: dict[str, Any] = await _json_or_empty(request, raw)
    repository = str(
        (payload.get("repository") or {}).get("html_url")
        or (payload.get("repository") or {}).get("clone_url")
        or payload.get("repository")
        or ""
    ).strip()
    revision = str(payload.get("after") or payload.get("ref") or "").strip()

    if not repository:
        raise problem(
            "argocd-webhook-unrecognised",
            detail=(
                "the payload names no repository, so there is nothing to record. Recording it anyway would "
                "put an entry in the history that matches no Application."
            ),
        )

    await session.execute(
        text(
            "INSERT INTO argocd_repository_events (id, repository, revision, payload, received_at) "
            "VALUES (:id, :repository, :revision, CAST(:payload AS jsonb), now())"
        ),
        {
            "id": str(uuid.uuid4()),
            "repository": repository[:1024],
            "revision": revision[:255],
            "payload": _json_dumps(payload),
        },
    )
    await session.commit()

    return WebhookAccepted(
        recorded=True,
        detail=(
            f"recorded a change to {repository}. NOTHING WAS SYNCED: a sync is a mutation and goes through "
            "the approval chokepoint. Enable `automated:` in the Application manifest if Git should be the "
            "authority for it."
        ),
    )


def _signature_matches(secret: str, raw: bytes, header: str | None) -> bool:
    """Constant-time HMAC comparison.

    `compare_digest` and not `==`: a byte-by-byte comparison leaks the position of the first difference
    through timing, which over enough requests is enough to forge a signature.
    """
    if not header:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.strip())


async def _json_or_empty(request: Request, raw: bytes) -> dict[str, Any]:
    import json

    if not raw:
        return {}
    try:
        decoded = json.loads(raw)
    except ValueError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _json_dumps(value: Any) -> str:
    import json

    return json.dumps(value)
