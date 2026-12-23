# SPDX-License-Identifier: Apache-2.0
"""The Policies page: the rules an organisation writes itself, and the bundle with ForgeOps' own that every agent holds.

A rule counts from the moment it is saved. `GovernanceChokepoint` reads the enabled ones for every decision, and OPA answers
with them and ForgeOps' own rules together. Only an administrator changes them, and every change is in the audit log.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy import select, text, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from src.audit.writer import AuditDraft, AuditWriter
from src.auth.dependencies import require_principal, require_role
from src.auth.models import UserRole
from src.auth.principal import Principal
from src.core.config import get_settings
from src.core.db import get_session
from src.core.errors import forbidden_problem, problem
from src.core.rule_port import CHANGES, InvalidRuleError, RuleBookPort, RulesUnavailableError
from src.core.tenancy import load_visible_project

from .bundle import PolicyBundleService
from .models import Policy
from .schemas import PolicyCreate, PolicyPage, PolicyRead, PolicyUpdate, Tried, TryRequest, TryResult

router = APIRouter(
    prefix="/policies",
    tags=["policies"],
    dependencies=[Depends(require_principal)],
)

Database = Annotated[AsyncSession, Depends(get_session)]
Caller = Annotated[Principal, Depends(require_principal)]
Administrator = Annotated[Principal, Depends(require_role(UserRole.ADMIN))]


def _rule_book(request: Request) -> RuleBookPort:
    return request.app.state.rule_book  # type: ignore[no-any-return]


def _writer(request: Request) -> AuditWriter:
    return request.app.state.audit_writer  # type: ignore[no-any-return]


async def _visible_scope(
    project_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_principal),
) -> None:
    """Rules may be stored, published and asked about for a project of the caller's organisation only."""
    if project_id is not None:
        await load_visible_project(session, project_id=project_id, tenant_id=principal.tenant_id)


@router.post("/publish", status_code=status.HTTP_202_ACCEPTED, summary="Publish ForgeOps' own rules to the agents")
async def publish_bundle(request: Request, actor: Administrator, session: Database) -> dict[str, Any]:
    """For whoever has changed the files in `policies/agent`. ForgeOps does it by itself when it starts.

    An agent takes the new rules when it connects the next time. Until then nothing is sent to it.
    """
    service = PolicyBundleService(session, get_settings().agent_policies_dir)
    bundle = service.build()
    digest = str(bundle.digest)
    await _record(
        request, session, actor, action="policy_bundle_published", resource=digest, reason="published by hand"
    )
    await service.publish(bundle)
    return {"digest": digest, "status": "publishing"}


@router.get(
    "/active-bundle",
    summary="Which policy bundle is active for a project",
    dependencies=[Depends(_visible_scope)],
)
async def get_active_bundle(
    project_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session),
    actor: Any = Depends(require_principal),
) -> dict[str, Any]:
    """Report the active bundle's digest, or `null` when nothing is published.

    WHY THIS EXISTS. The Onboarding screen showed "Not checked" against *publish the policy bundle*
    because no read route could report it — and that reads as "not working" rather than "nobody
    looked". It is a one-row query the chokepoint was already making on every submission
    (`_active_bundle_digest`), so the step was permanently unverifiable for want of an endpoint that
    already had its SQL written.

    IT MATTERS MORE THAN A TICK. Pairing pins a device to the project's active digest, and the
    chokepoint refuses every submission whose device pin differs from it. So "nothing is published"
    is the cause of a `policy-bundle-stale` refusal an operator would otherwise have to infer from a
    rejected change set.

    THE SAME PREDICATE THE CHOKEPOINT USES, including `project_id IS NULL`: an installation-wide
    bundle is active for a project that has none of its own, and answering `null` here while the
    chokepoint saw one would make this endpoint a second, disagreeing opinion.
    """
    row = (
        (
            await session.execute(
                text(
                    "SELECT digest, created_at FROM policy_bundles "
                    "WHERE active AND (project_id = :project OR project_id IS NULL) "
                    "ORDER BY project_id NULLS LAST, created_at DESC LIMIT 1"
                ),
                {"project": project_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return {"digest": None, "published_at": None}
    return {
        "digest": row["digest"],
        "published_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


#: Page size ceiling, mirroring `projects.MAX_PAGE_SIZE` so one concept has one bound.
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25


def _tenant_clause(tenant_id: uuid.UUID | None) -> Any:
    """Row visibility for policies.

    `IS NULL` is matched explicitly rather than skipped, for the reason `projects/routes.py` states:
    a principal with no tenant must see only rows with no tenant, and omitting the predicate in that
    case would show it every policy in the installation.
    """
    return Policy.tenant_id.is_(None) if tenant_id is None else Policy.tenant_id == tenant_id


async def load_visible_policy(session: AsyncSession, *, policy_id: uuid.UUID, tenant_id: uuid.UUID | None) -> Policy:
    """One policy the caller's tenant may see, or the non-disclosing 403.

    THE READ PATH WAS NOT TENANT-SCOPED. `get_policy`, `update_policy`, `delete_policy` and the
    dry-run all did `session.get(Policy, policy_id)` and answered `404 Policy not found` when the
    row was absent — so any authenticated caller could read, rewrite or delete another tenant's
    governance rules by id, and the 404/200 split was an enumeration oracle for policy ids on top of
    that. Fixed here rather than in four places, and answered with `forbidden_problem()` so the body
    is byte-identical whether the policy does not exist or belongs to someone else (§4.2, Q-20) —
    the same line `load_visible_project` and `GovernanceChokepoint._admit` take.
    """
    result = await session.execute(select(Policy).where(Policy.id == policy_id, _tenant_clause(tenant_id)))
    policy = result.scalar_one_or_none()
    if policy is None:
        raise forbidden_problem()
    return policy


def encode_cursor(created_at: datetime, policy_id: uuid.UUID) -> str:
    """Base64url of `"<created_at>|<id>"`, for the reason `projects.encode_cursor` gives.

    A raw cursor contains `+00:00`, and `+` in a query string decodes to a space, so the round trip
    breaks. Encoding removes the class of problem rather than escaping one character.
    """
    raw = f"{created_at.isoformat()}|{policy_id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Split a cursor, raising `ValueError` on anything malformed."""
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - any decode failure is one malformed-cursor answer
        raise ValueError("a cursor must be base64url of '<created_at>|<id>'") from exc
    timestamp, _, raw_id = raw.partition("|")
    if not timestamp or not raw_id:
        raise ValueError("a cursor must be base64url of '<created_at>|<id>'")
    return datetime.fromisoformat(timestamp), uuid.UUID(raw_id)


@router.get("", response_model=PolicyPage, summary="List the caller's stored policies")
async def list_policies(
    session: AsyncSession = Depends(get_session),
    principal: Principal = Depends(require_principal),
    project_id: uuid.UUID | None = None,
    enabled: bool | None = None,
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    cursor: str | None = None,
) -> PolicyPage:
    """Enumerate stored policies for the caller's tenant, newest first.

    THE ROUTE THAT DID NOT EXIST. This module published publish, templates, create, read, update,
    delete and test — every operation on a policy you already know the id of, and no way to learn an
    id. So a policy management screen was unbuildable: the only enumerable thing was the immutable
    template list, which is why `/policies` was a read-only wall of templates.

    `project_id` filters to one project's policies; passing it with no value is not the same as
    omitting it, so a global policy (`project_id IS NULL`) is reachable only by omitting the filter.
    That asymmetry is deliberate — a "global" filter would be a second meaning for an absent
    parameter.
    """
    clauses = [_tenant_clause(principal.tenant_id)]
    if project_id is not None:
        clauses.append(Policy.project_id == project_id)
    if enabled is not None:
        clauses.append(Policy.enabled == enabled)
    if cursor is not None:
        try:
            timestamp, last_id = decode_cursor(cursor)
        except ValueError as exc:
            raise RequestValidationError(
                [{"loc": ("query", "cursor"), "msg": str(exc), "type": "value_error"}]
            ) from exc
        clauses.append(tuple_(Policy.created_at, Policy.id) < (timestamp, last_id))

    # One row more than asked for, so "is there a next page" is answered by the data rather than by
    # a second COUNT that could disagree with it.
    result = await session.execute(
        select(Policy).where(*clauses).order_by(Policy.created_at.desc(), Policy.id.desc()).limit(limit + 1)
    )
    rows = list(result.scalars())
    has_more = len(rows) > limit
    rows = rows[:limit]
    return PolicyPage(
        policies=[PolicyRead.model_validate(row, from_attributes=True) for row in rows],
        next_cursor=encode_cursor(rows[-1].created_at, rows[-1].id) if has_more and rows else None,
    )


async def _record(
    request: Request, session: AsyncSession, actor: Principal, *, action: str, resource: str, reason: str
) -> None:
    await _writer(request).append(
        session,
        AuditDraft(
            action=action,
            resource_kind="policy",
            resource_id=resource,
            reason=reason,
            outcome="allowed",
            actor_kind="user",
            actor_user_id=actor.user_id,
            tenant_id=actor.tenant_id,
        ),
    )


async def _checked(book: RuleBookPort, rule: str, parameters: dict[str, Any]) -> None:
    """Refuse a text that could not decide, before anything relies on it."""
    if not rule.strip() and parameters:
        return  # it only gives values to ForgeOps' own rules
    try:
        await book.check(rule)
    except InvalidRuleError as error:
        raise problem("policy-invalid", detail=str(error)) from error
    except RulesUnavailableError as error:
        raise problem(
            "dependency-unavailable", detail=f"{error}. Without OPA nothing can be said about a rule."
        ) from error


async def _written(session: AsyncSession, policy: Policy) -> None:
    name = policy.name
    session.add(policy)
    try:
        await session.flush()
    except IntegrityError as error:
        await session.rollback()
        raise problem("policy-invalid", detail=f"This project has a rule called '{name}' already.") from error


@router.get("/changes", summary="What a rule can be asked about, in words")
async def list_changes() -> list[dict[str, str]]:
    return [{"operation": operation, "what": what} for operation, what in CHANGES.items()]


@router.post("/try", response_model=TryResult, summary="Ask a rule about examples, without keeping it")
async def try_rule(body: TryRequest, request: Request) -> TryResult:
    """The answers come from the same OPA that decides, so what is shown is what will happen."""
    now = datetime.now(UTC)
    try:
        said = await _rule_book(request).try_out(body.rego_rules, [one.situation(now) for one in body.examples])
    except InvalidRuleError as error:
        raise problem("policy-invalid", detail=str(error)) from error
    except RulesUnavailableError as error:
        raise problem("dependency-unavailable", detail=str(error)) from error
    return TryResult(answers=[Tried(decision=one.decision, reason=one.reason) for one in said])


@router.post("", response_model=PolicyRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(_visible_scope)])
async def create_policy(
    policy_in: PolicyCreate,
    request: Request,
    actor: Administrator,
    session: Database,
    project_id: uuid.UUID | None = None,
) -> Policy:
    """Keep a rule for one project, or for all projects of the organisation. It counts at once, unless it is switched off."""
    await _checked(_rule_book(request), policy_in.rego_rules, policy_in.parameters)
    policy = Policy(**policy_in.model_dump(), project_id=project_id, tenant_id=actor.tenant_id)
    await _written(session, policy)
    await _record(
        request, session, actor, action="policy_created", resource=str(policy.id), reason=f"the rule '{policy.name}'"
    )
    await session.commit()
    await session.refresh(policy)
    return policy


@router.get("/{policy_id}", response_model=PolicyRead)
async def get_policy(policy_id: uuid.UUID, session: Database, principal: Caller) -> Policy:
    return await load_visible_policy(session, policy_id=policy_id, tenant_id=principal.tenant_id)


@router.patch("/{policy_id}", response_model=PolicyRead)
async def update_policy(
    policy_id: uuid.UUID, policy_in: PolicyUpdate, request: Request, actor: Administrator, session: Database
) -> Policy:
    policy = await load_visible_policy(session, policy_id=policy_id, tenant_id=actor.tenant_id)
    changed = policy_in.model_dump(exclude_unset=True, exclude_none=True)
    # One that is switched on has to be able to decide, whenever it was written.
    if "rego_rules" in changed or changed.get("enabled"):
        await _checked(
            _rule_book(request),
            changed.get("rego_rules", policy.rego_rules),
            changed.get("parameters", policy.parameters),
        )
    for key, value in changed.items():
        setattr(policy, key, value)
    await _written(session, policy)
    if set(changed) == {"enabled"}:
        what = "switched on" if changed["enabled"] else "switched off"
    else:
        what = f"changed: {', '.join(sorted(changed))}"
    await _record(
        request,
        session,
        actor,
        action="policy_updated",
        resource=str(policy.id),
        reason=f"the rule '{policy.name}' {what}",
    )
    await session.commit()
    await session.refresh(policy)
    return policy


@router.delete("/{policy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_policy(policy_id: uuid.UUID, request: Request, actor: Administrator, session: Database) -> None:
    policy = await load_visible_policy(session, policy_id=policy_id, tenant_id=actor.tenant_id)
    await session.delete(policy)
    await _record(
        request, session, actor, action="policy_deleted", resource=str(policy_id), reason=f"the rule '{policy.name}'"
    )
    await session.commit()
