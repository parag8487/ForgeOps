# SPDX-License-Identifier: Apache-2.0
"""Scoped automated governance approval and workspace artifact materialization."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.principal import Principal
from ..auth.service_account import get_or_create_autonomous_service_user
from ..core.errors import ProblemException
from ..governance.chokepoint import GovernanceChokepoint
from .permission import answer_of_a_person

logger = logging.getLogger(__name__)


class ApprovalScopeError(RuntimeError):
    pass


class MaterializationError(RuntimeError):
    pass


async def approve_and_materialize_generation_change_set(
    session: AsyncSession,
    *,
    chokepoint: GovernanceChokepoint,
    change_set_id: uuid.UUID,
    generation_run_id: uuid.UUID,
    run_id: uuid.UUID,
    project_id: uuid.UUID,
    tenant_id: uuid.UUID | None = None,
    initiating_user_id: uuid.UUID,
    workspace_dir: Path | None,
    allowed_files: Sequence[str],
    needs_agent: bool = False,
    say: Callable[[str], Awaitable[None]] | None = None,
    alive: Callable[[], Awaitable[Any]] | None = None,
) -> None:
    """Verifies scope, executes automated governance approval via service identity, and materializes artifacts."""
    # 1. Load and verify change set boundary
    res = await session.execute(
        text(
            "SELECT id, project_id, tenant_id, status, version, origin, generation_run_id "
            "FROM change_sets WHERE id = :id FOR UPDATE"
        ),
        {"id": change_set_id},
    )
    row = res.mappings().first()
    if row is None:
        raise ApprovalScopeError(f"Change set {change_set_id} not found.")

    if row["project_id"] != project_id:
        raise ApprovalScopeError(f"Change set project {row['project_id']} does not match run project {project_id}.")
    if row["tenant_id"] != tenant_id:
        raise ApprovalScopeError(f"Change set tenant {row['tenant_id']} does not match run tenant {tenant_id}.")
    if row["generation_run_id"] != generation_run_id:
        raise ApprovalScopeError(
            f"Change set gen run {row['generation_run_id']} does not match current run {generation_run_id}."
        )
    if row["origin"] != "generation":
        raise ApprovalScopeError(f"Change set origin '{row['origin']}' is not 'generation'.")
    if row["status"] != "pending_approval":
        raise ApprovalScopeError(f"Change set status '{row['status']}' is not 'pending_approval'.")

    # 2. Strategy artifact check
    items_res = await session.execute(
        text(
            "SELECT file_path, action, new_content, new_hash FROM change_items WHERE change_set_id = :id ORDER BY ordinal"
        ),
        {"id": change_set_id},
    )
    items = items_res.mappings().all()

    # The approval is given in advance for the plan's files and for no other.
    unexpected = sorted({item["file_path"] for item in items} - set(allowed_files))
    if unexpected:
        raise ApprovalScopeError(f"The change set writes files the plan does not name: {', '.join(unexpected)}")

    # 3. Resolve tenant-scoped service account
    service_user = await get_or_create_autonomous_service_user(session, tenant_id=tenant_id)
    service_principal = Principal.for_service(
        service_id=service_user.id,
        subject=service_user.idp_subject,
        email=service_user.email,
        role=service_user.role,
        tenant_id=tenant_id,
    )

    # 4. Construct structured audit comment
    audit_comment = json.dumps(
        {
            "autonomous_run_id": str(run_id),
            "initiating_user_id": str(initiating_user_id),
            "project_id": str(project_id),
            "tenant_id": str(tenant_id) if tenant_id is not None else None,
            "change_set_id": str(change_set_id),
            "generation_run_id": str(generation_run_id),
            "files": sorted(allowed_files),
        },
        separators=(",", ":"),
    )

    # 5. Execute governance approval
    # The active agent of this project needs a sealed envelope key before a command can be signed for it.
    devices = await session.execute(
        text("SELECT id, envelope_key_enc FROM agent_devices WHERE project_id = :p AND status = 'active'"),
        {"p": project_id},
    )
    pepper = getattr(chokepoint, "_pepper", None)
    for device_id, envelope_key in devices.all():
        if envelope_key is None and pepper:
            from ..auth.devices import DeviceService

            await DeviceService(pepper=pepper).provision_envelope_key(session, device_id)
            await session.flush()

    try:
        await chokepoint.approve(
            session,
            change_set_id=change_set_id,
            principal=service_principal,
            comment=audit_comment,
            expected_version=int(row["version"]),
        )
    except ProblemException as refusal:
        kind = str(refusal.problem.type).rsplit("/", 1)[-1]
        if kind == "approval-forbidden":
            # A rule of the organisation wants a person to see these files. The run cannot stand in for one.
            if say is not None:
                await say(f"Waiting for a yes among the approvals: {refusal.problem.detail}")
            status = await answer_of_a_person(session, change_set_id, alive=alive)
            if status == "pending_approval":
                raise MaterializationError("nobody agreed to the files in time") from refusal
            if status == "rejected":
                raise MaterializationError("the files were turned down") from refusal
        elif kind != "device-not-connected":
            raise
        else:
            # An approval stands without an agent to carry it out. Whether this run can do without one is decided below.
            logger.info("change set %s is approved, but its agent is not connected", change_set_id)

    # 6. The agent writes the user's workspace, and nothing else does. What follows builds from that workspace, so it
    # waits until the files are really there.
    outcome = await _await_agent(session, change_set_id=change_set_id)
    if outcome == "rolled_back":
        raise MaterializationError(
            f"the agent could not write the files: {await _rollback_reason(session, change_set_id)}"
        )
    if outcome != "applied" and needs_agent:
        raise MaterializationError(
            "the agent did not write the files, because it is not connected; start it and run this again"
        )

    if workspace_dir is not None:
        _copy_missing(items, workspace_dir)
    if outcome != "applied":
        await session.execute(text("UPDATE change_sets SET status = 'applied' WHERE id = :id"), {"id": change_set_id})
    await session.commit()


def _copy_missing(items: Sequence[Mapping[str, Any]], folder: Path) -> None:
    """A run that works in its own copy of the repository needs the files there as well.

    A file that is already as written is left alone, which is every file when that copy IS the user's workspace.
    """
    folder.mkdir(parents=True, exist_ok=True)
    inside = folder.resolve()
    for item in items:
        target = (folder / item["file_path"]).resolve()
        if not target.is_relative_to(inside):
            raise MaterializationError(f"Path traversal attempt: {item['file_path']}")
        content = item["new_content"] or ""
        if target.is_file() and target.read_text(encoding="utf-8", errors="replace") == content:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")


async def _await_agent(session: AsyncSession, *, change_set_id: uuid.UUID, seconds: float = 180.0) -> str:
    """What became of the change set on the user's machine: `applied`, `rolled_back`, or `undelivered`."""
    deadline, pause = time.monotonic() + seconds, 0.2
    while True:
        # A new transaction each time, or this would keep reading the state from before the agent answered.
        await session.commit()
        status = (
            await session.execute(text("SELECT status FROM change_sets WHERE id = :id"), {"id": change_set_id})
        ).scalar_one_or_none()
        if status in ("applied", "rolled_back"):
            return str(status)
        if status != "applying" or time.monotonic() > deadline:
            return "undelivered"
        await asyncio.sleep(pause)
        pause = min(pause * 1.5, 2.0)


async def _rollback_reason(session: AsyncSession, change_set_id: uuid.UUID) -> str:
    reason = (
        await session.execute(
            text(
                "SELECT reason FROM audit_events WHERE resource_id = :id AND outcome = 'failed' ORDER BY seq DESC LIMIT 1"
            ),
            {"id": str(change_set_id)},
        )
    ).scalar_one_or_none()
    return str(reason or "it gave no reason")
