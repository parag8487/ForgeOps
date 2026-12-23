# SPDX-License-Identifier: Apache-2.0
"""Incident routes. Phase 2 §2.11: what happened, what is known about it, and that it is over.

Finding the cause and repairing it is `POST /projects/{id}/fix` with the incident's id, the same engineer as for a failed
deployment. What it concludes is kept with the incident and read here.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal, require_role, visible_project
from ..auth.models import UserRole
from ..auth.principal import Principal
from ..core.db import get_session
from ..core.errors import problem
from ..core.tenancy import tenant_clause, tenant_params

router = APIRouter(tags=["incidents"])


async def visible_incident(session: AsyncSession, incident_id: uuid.UUID, principal: Principal) -> RowMapping:
    """An incident of the caller's organisation. Any other is as absent as one that never happened."""
    found = await session.execute(
        text(
            "SELECT i.id, i.project_id, i.source, i.severity, i.title, i.fingerprint, i.occurrences, i.origin_kind, "  # noqa: S608
            "i.origin_id, i.detail, i.detected_at, i.last_seen_at, i.resolved_at, p.tenant_id "
            "FROM incidents i JOIN projects p ON p.id = i.project_id "
            f"WHERE i.id = :id AND p.{tenant_clause(principal.tenant_id)}"
        ),
        {"id": incident_id, **tenant_params(principal.tenant_id)},
    )
    incident = found.mappings().one_or_none()
    if incident is None:
        raise problem("incident-absent", detail="No such incident.")
    return incident


@router.get("/projects/{project_id}/incidents", dependencies=[Depends(visible_project)])
async def list_incidents(
    project_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    include_resolved: bool = False,
) -> dict[str, Any]:
    """The incident list, newest first, with the latest analysis state on each row.

    THE ANALYSIS STATE IS JOINED IN rather than left to the detail view, because a list that showed only
    titles would make an operator open every row to find which ones were diagnosed. `not_analysed` where
    there is no analysis row at all -- the LEFT JOIN's null is translated rather than rendered as blank.
    """
    rows = (
        await session.execute(
            text(
                """
                SELECT i.id, i.source, i.severity, i.title, i.occurrences,
                       i.detected_at, i.last_seen_at, i.resolved_at,
                       i.origin_kind, i.origin_id,
                       COALESCE(a.state, 'not_analysed') AS analysis_state,
                       a.evidence_reachable, a.evidence_consulted
                FROM incidents i
                LEFT JOIN LATERAL (
                    SELECT state, evidence_reachable, evidence_consulted
                    FROM incident_analyses
                    WHERE incident_id = i.id
                    ORDER BY created_at DESC
                    LIMIT 1
                ) a ON TRUE
                WHERE i.project_id = :project_id
                  AND (:include_resolved OR i.resolved_at IS NULL)
                ORDER BY i.last_seen_at DESC
                LIMIT 200
                """
            ),
            {"project_id": project_id, "include_resolved": include_resolved},
        )
    ).mappings()

    incidents = [dict(row) for row in rows]
    return {
        "incidents": incidents,
        # Stated so an empty list is never ambiguous. A panel receiving `[]` alone cannot tell "nothing has
        # failed" from "this project has never been observed", and those call for different responses.
        "explanation": (
            f"{len(incidents)} incident(s) recorded for this project."
            if incidents
            else (
                "No incidents have been recorded for this project. That means nothing has been INGESTED -- "
                "which is not the same as nothing having failed, if the sources that feed ingestion are not "
                "running."
            )
        ),
    }


@router.get("/incidents/{incident_id}")
async def read_incident(
    incident_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """One incident with every piece of evidence and every analysis.

    EVERY analysis, not the latest: a first attempt that reached two sources and a later one that reached
    five are both part of the record, and replacing the first would hide that the conclusion changed.
    """
    incident = await visible_incident(session, incident_id, principal)

    evidence = [
        dict(row)
        for row in (
            await session.execute(
                text(
                    """
                    SELECT kind, reachable, summary, detail, collected_at
                    FROM incident_evidence WHERE incident_id = :id ORDER BY collected_at
                    """
                ),
                {"id": incident_id},
            )
        ).mappings()
    ]

    analyses = [
        dict(row)
        for row in (
            await session.execute(
                text(
                    """
                    SELECT id, state, problem, location, fix, evidence_reachable,
                           evidence_consulted, model, served_from, created_at
                    FROM incident_analyses WHERE incident_id = :id ORDER BY created_at DESC
                    """
                ),
                {"id": incident_id},
            )
        ).mappings()
    ]

    unreachable = [record["kind"] for record in evidence if not record["reachable"]]
    return {
        "incident": {name: value for name, value in incident.items() if name != "tenant_id"},
        "evidence": evidence,
        "analyses": analyses,
        # The sentence the detail view renders above everything. Composed here so every client says the
        # same thing about the same condition.
        "evidence_caveat": (
            "Every evidence source consulted was readable."
            if evidence and not unreachable
            else (
                f"{len(unreachable)} of {len(evidence)} evidence sources could not be read "
                f"({', '.join(sorted(set(unreachable)))}). Any conclusion below was reached without them."
            )
            if evidence
            else (
                "No evidence has been collected for this incident, so nothing below has been analysed. "
                "The incident itself was observed and recorded."
            )
        ),
    }


@router.post(
    "/incidents/{incident_id}/resolve",
    summary="Say that an incident is over",
    dependencies=[Depends(require_role(UserRole.ADMIN, UserRole.DEVELOPER))],
)
async def resolve_incident(
    incident_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """Close it. A deployment that works closes its own failures; this is for everything else.

    The same problem coming back afterwards is a new incident.
    """
    await visible_incident(session, incident_id, principal)
    closed = await session.execute(
        text("UPDATE incidents SET resolved_at = COALESCE(resolved_at, now()) WHERE id = :id RETURNING resolved_at"),
        {"id": incident_id},
    )
    resolved_at = closed.scalar_one()
    await session.commit()
    return {"resolved_at": resolved_at}
