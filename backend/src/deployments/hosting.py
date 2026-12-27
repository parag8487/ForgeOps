# SPDX-License-Identifier: Apache-2.0
"""What is delivered to Vercel, as a deployment like every other: listed, opened, looked at and removed.

A run used to be the only one who knew about it. So the page of deployments stayed empty, nobody could take the site down,
and the engineer said that nothing had been deployed.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.errors import problem
from ..core.logging import redact_secrets
from ..integrations.github_link import derive_link_key, unseal_token
from .autonomous_service import plan_steps
from .service import DeploymentRecord, manifest_digest

if TYPE_CHECKING:
    from .autonomous_models import AutonomousDeployment

logger = logging.getLogger(__name__)

API: Final = "https://api.vercel.com"
#: A project on Vercel that is this much older than our first deployment to it was there before ForgeOps.
_SLACK_SECONDS: Final = 120


# ─── the row ──────────────────────────────────────────────────────────────────


async def _environment(session: AsyncSession, run: AutonomousDeployment) -> uuid.UUID | None:
    return (
        await session.execute(
            text(
                "SELECT id FROM environments WHERE project_id = :p AND id = coalesce(CAST(:e AS uuid), id) "
                "ORDER BY position LIMIT 1"
            ),
            {"p": run.project_id, "e": (run.configuration or {}).get("environment_id")},
        )
    ).scalar_one_or_none()


async def begun(session: AsyncSession, run: AutonomousDeployment, *, site: str) -> uuid.UUID | None:
    """Show the delivery from its first moment. None when the project has no environment to show it in."""
    environment = await _environment(session, run)
    if environment is None:
        return None
    steps = plan_steps(run)
    index = next((i for i, step in enumerate(steps) if step.get("kind") == "vercel"), 0)
    step = steps[index] if index < len(steps) else {}
    delivery = {"kind": "vercel", "title": step.get("title") or "Deploy it to Vercel", "step": index, "site": site}
    row = uuid.uuid4()
    plan = (run.configuration or {}).get("plan_id")
    await session.execute(
        text(
            "INSERT INTO deployments (id, project_id, environment_id, tenant_id, status, manifests, manifest_digest, "
            "requested_by, plan_id, delivery) SELECT :id, p.id, :environment, p.tenant_id, 'applying', "
            "CAST(:manifests AS jsonb), :digest, :user, (SELECT q.id FROM deployment_plans q WHERE q.id = CAST(:plan AS uuid)), "
            "CAST(:delivery AS jsonb) FROM projects p WHERE p.id = :project"
        ),
        {
            "id": row,
            "project": run.project_id,
            "environment": environment,
            "manifests": json.dumps([site]),
            "digest": manifest_digest([site]),
            "user": run.created_by,
            "plan": plan,
            "delivery": json.dumps(delivery),
        },
    )
    await session.commit()
    return row


async def ended(
    session: AsyncSession, row: uuid.UUID | None, *, passed: bool, details: Mapping[str, Any], message: str
) -> None:
    """How the delivery ended, in the words every other deployment uses."""
    if row is None:
        return
    address = details.get("verified_url") or details.get("deployment_url")
    if passed and (alias := details.get("alias")):
        address = alias if str(alias).startswith("http") else f"https://{alias}"
    report = {
        "kind": "vercel",
        "address": address if passed else None,
        "site": details.get("project_name"),
        "vercel_deployment": details.get("deployment_id"),
        "build_log": details.get("inspector_url"),
        "phase": None if passed else "vercel",
        "error": None if passed else redact_secrets(message)[:4000],
        "output": None if passed else details.get("output") or None,
        "workloads": [
            {
                "kind": "website",
                "name": details.get("project_name") or "website",
                "ready": passed,
                "detail": str(details.get("ready_state") or ""),
            }
        ],
    }
    await session.execute(
        text(
            "UPDATE deployments SET status = :status, healthy = :ok, stable = :ok, report = CAST(:report AS jsonb), "
            "completed_at = now() WHERE id = :id AND status = 'applying'"
        ),
        {
            "id": row,
            "status": "applied" if passed else "failed",
            "ok": passed,
            "report": json.dumps({k: v for k, v in report.items() if v is not None}),
        },
    )
    await session.commit()


# ─── what is there now ────────────────────────────────────────────────────────


async def _token(session: AsyncSession, *, user_id: uuid.UUID | None, pepper: str) -> str:
    sealed = (
        await session.execute(
            text("SELECT encrypted_value FROM provider_credentials WHERE key_ref = :r"), {"r": f"vercel:{user_id}"}
        )
    ).scalar_one_or_none()
    if sealed is None or user_id is None:
        raise problem(
            "cloud-needed",
            detail="No Vercel account is connected any more. Connect it under Integrations, and try again.",
        )
    return str(unseal_token(bytes(sealed), user_id=user_id, key=derive_link_key(pepper))).strip()


@asynccontextmanager
async def vercel(
    session: AsyncSession, *, user_id: uuid.UUID | None, app_state: Any
) -> AsyncIterator[httpx.AsyncClient]:
    """Vercel, signed in as the user. A test puts its own transport into `app.state.vercel_transport`."""
    token = await _token(session, user_id=user_id, pepper=app_state.settings.envelope_pepper.get_secret_value())
    async with httpx.AsyncClient(
        base_url=API,
        headers={"Authorization": " ".join(("Bearer", token))},
        timeout=httpx.Timeout(30.0, connect=10.0),
        transport=getattr(app_state, "vercel_transport", None),
    ) as client:
        yield client


def _refused(doing: str, answer: httpx.Response) -> Exception:
    if answer.status_code in (401, 403):
        return problem(
            "cloud-refused", detail=f"Vercel did not let us {doing}. Connect the account again under Integrations."
        )
    return problem(
        "vercel-deploy-failed",
        detail=f"Vercel did not {doing} ({answer.status_code}): {redact_secrets(answer.text)[:400]}",
    )


async def look(
    session: AsyncSession, record: DeploymentRecord, *, user_id: uuid.UUID | None, app_state: Any
) -> dict[str, Any]:
    report = dict(record.report or {})
    site, address = report.get("site") or record.manifests[0], report.get("address")
    part = {"name": site, "type": "website", "state": "unknown", "healthy": None, "has_log": False}
    seen: dict[str, Any] = {
        "kind": "vercel",
        "parts": [part],
        "address": address,
        "observed_at": datetime.now(UTC).isoformat(),
    }
    if report.get("build_log"):
        part["detail"] = "Its build log is on Vercel."
    async with vercel(session, user_id=user_id, app_state=app_state) as client:
        try:
            answer = await client.get(f"/v13/deployments/{report.get('vercel_deployment')}")
        except httpx.HTTPError as error:
            raise problem(
                "dependency-unavailable", detail=f"Vercel could not be reached: {type(error).__name__}"
            ) from error
        if answer.status_code == 404:
            return seen | {"parts": [], "notes": ["Vercel does not have it any more. Somebody has removed it there."]}
        if not answer.is_success:
            raise _refused("look at it", answer)
        state = str(answer.json().get("readyState") or "unknown")
    part |= {
        "state": {"READY": "is online", "BUILDING": "is being built"}.get(state, state.lower()),
        "healthy": state == "READY",
    }
    return seen


# ─── taking it down ───────────────────────────────────────────────────────────


async def take_down(
    session: AsyncSession, record: DeploymentRecord, *, user_id: uuid.UUID | None, app_state: Any
) -> list[str]:
    """Remove what ForgeOps has put on Vercel for this place, and nothing that was there before. Says what became of it."""
    rows = (
        await session.execute(
            text(
                "SELECT report ->> 'vercel_deployment' AS id, created_at FROM deployments WHERE environment_id = :e "
                "AND delivery ->> 'kind' = 'vercel' AND manifests ->> 0 = :site ORDER BY created_at"
            ),
            {"e": record.environment_id, "site": record.manifests[0]},
        )
    ).all()
    ours = [str(row.id) for row in rows if row.id]
    began = min((row.created_at for row in rows), default=None)
    site = record.manifests[0]
    async with vercel(session, user_id=user_id, app_state=app_state) as client:
        try:
            found = await client.get(f"/v9/projects/{site}")
            if found.status_code == 404:
                return [f"{site} is not on Vercel any more."]
            if not found.is_success:
                raise _refused(f"look at {site}", found)
            project = found.json()
            made = datetime.fromtimestamp(float(project.get("createdAt") or 0) / 1000, UTC)
            is_ours = began is not None and (made - began).total_seconds() > -_SLACK_SECONDS
            if is_ours:
                gone = await client.delete(f"/v9/projects/{project['id']}")
                if not gone.is_success and gone.status_code != 404:
                    raise _refused(f"remove {site}", gone)
                return [f"{site} and everything in it is removed from Vercel."]
            for one in ours:
                gone = await client.delete(f"/v13/deployments/{one}")
                if not gone.is_success and gone.status_code != 404:
                    raise _refused(f"remove a deployment of {site}", gone)
            return [
                f"{len(ours)} deployment{'s' if len(ours) != 1 else ''} of {site} removed from Vercel.",
                f"The project {site} was on Vercel before ForgeOps used it, so it stays there. An older version of the site may "
                "be shown at its address again.",
            ]
        except httpx.HTTPError as error:
            raise problem(
                "dependency-unavailable", detail=f"Vercel could not be reached: {type(error).__name__}"
            ) from error


async def record_removal(
    session: AsyncSession, record: DeploymentRecord, *, user_id: uuid.UUID | None, told: list[str], environment: str
) -> uuid.UUID:
    """The end of it, as a deployment that took everything away. This is how every other kind is remembered too."""
    row = uuid.uuid4()
    delivery = {**(record.delivery or {}), "destroy": True, "title": f"Take down {environment}"}
    await session.execute(
        text(
            "INSERT INTO deployments (id, project_id, environment_id, tenant_id, status, healthy, stable, manifests, "
            "manifest_digest, requested_by, plan_id, delivery, report, completed_at) SELECT :id, d.project_id, d.environment_id, "
            "d.tenant_id, 'applied', true, false, d.manifests, d.manifest_digest, :user, d.plan_id, CAST(:delivery AS jsonb), "
            "CAST(:report AS jsonb), clock_timestamp() FROM deployments d WHERE d.id = :from"
        ),
        {
            "id": row,
            "from": record.id,
            "user": user_id,
            "delivery": json.dumps(delivery),
            "report": json.dumps({"kind": "vercel", "output": "\n".join(told), "destroys": True}),
        },
    )
    await session.commit()
    return row
