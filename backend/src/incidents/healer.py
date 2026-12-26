# SPDX-License-Identifier: Apache-2.0
"""Carries out a safe remedy: for the person who asks for it on the page, and for the watchman when nobody is looking.

Both go the same way: the limits, governance, and a row that says what was done or why it was not.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.principal import Principal
from ..core.errors import ProblemException, problem
from .healing import HealingPlan, HealingRefusedError, check_guard_rails, plan_from_incident, record_action

logger = logging.getLogger(__name__)

#: What became of an action is what became of the change it was carried out with. Nobody else writes it down.
_SETTLE: Final = text(
    "UPDATE healing_actions h SET state = CASE WHEN c.status = 'applied' THEN 'succeeded' ELSE 'failed' END, "
    "completed_at = now(), note = CASE WHEN c.status = 'applied' THEN h.note "
    "ELSE left(h.note || ' It did not work: ' || coalesce(c.result ->> 'error', c.status), 2000) END "
    "FROM change_sets c WHERE h.incident_id = :incident AND h.state = 'executing' AND c.id = h.change_set_id "
    "AND c.status IN ('applied', 'rejected_by_policy', 'blocked', 'rejected', 'expired', 'rolled_back', 'conflicted')"
)


async def settle(session: AsyncSession, incident_id: uuid.UUID) -> None:
    await session.execute(_SETTLE, {"incident": incident_id})


async def carry_out(
    session: AsyncSession,
    *,
    incident_id: uuid.UUID,
    project_id: uuid.UUID,
    plan: HealingPlan,
    principal: Principal,
    environment: str,
    chokepoint: Any,
) -> tuple[uuid.UUID, uuid.UUID | None]:
    """The action and its change. The limits have been checked. Whoever calls this has made sure that the remedy is a safe one."""
    action_id = await record_action(session, incident_id=incident_id, plan=plan, state="executing")
    await session.commit()
    args = plan.arguments
    try:
        submission = await chokepoint.transit_host_action(
            session,
            project_id=project_id,
            principal=principal,
            operation=plan.operation,
            target=str(args.get("container") or f"{args.get('kind')}/{args.get('name')}"),
            args=args,
            environment_name=environment,
            # A remedy of the safe set needs nobody's yes. A rule may still ask for one.
            environment_requires_approval=False,
            reason=f"self-healing: {plan.rationale}",
        )
    except Exception as exc:  # noqa: BLE001 - a governance refusal is an outcome, not a server fault
        # It counts as failed, so it is not tried again: an automatic system does not argue with the rules it is under.
        await session.execute(
            text("UPDATE healing_actions SET state = 'failed', completed_at = now(), note = :note WHERE id = :id"),
            {"id": action_id, "note": f"governance refused: {str(exc)[:500]}"},
        )
        await session.commit()
        raise problem(
            "healing-refused",
            detail=(
                f"Governance refused this action: {exc}. It has been recorded as failed, so it will not be "
                "retried automatically."
            ),
        ) from exc
    change_set_id = getattr(submission, "change_set_id", None)
    await session.execute(
        text("UPDATE healing_actions SET change_set_id = :cs WHERE id = :id"), {"cs": change_set_id, "id": action_id}
    )
    await session.commit()
    return action_id, change_set_id


class IncidentHealer:
    """What the watchman may do about a deployment that stopped working. Satisfies `deployments.watchman.Healer`."""

    def __init__(self, chokepoint: Callable[[], Any]) -> None:
        self._chokepoint = chokepoint

    async def heal(
        self, session: AsyncSession, *, deployment_id: uuid.UUID, principal: Principal, environment: str
    ) -> int:
        """Start again what is out of order, if the limits allow it now. Returns how much was started again."""
        incidents = (
            (
                await session.execute(
                    text(
                        "SELECT id, project_id, source, detail FROM incidents WHERE resolved_at IS NULL "
                        "AND origin_kind = 'deployment' AND origin_id = :id AND source IN ('container_exit', 'kubernetes_event')"
                    ),
                    {"id": str(deployment_id)},
                )
            )
            .mappings()
            .all()
        )
        started = 0
        for incident in incidents:
            await settle(session, incident["id"])
            try:
                plan = plan_from_incident(source=str(incident["source"]), detail=_detail(incident))
                await check_guard_rails(session, incident_id=incident["id"], remedy=plan.remedy)
                if not plan.auto:
                    continue
                await carry_out(
                    session,
                    incident_id=incident["id"],
                    project_id=incident["project_id"],
                    plan=plan,
                    principal=principal,
                    environment=environment,
                    chokepoint=self._chokepoint(),
                )
                started += 1
            except HealingRefusedError:
                continue  # too soon, too often, or nothing to start again. The incident stays open for a person.
            except ProblemException as refused:
                logger.info("healing: incident %s: %s", incident["id"], refused.problem.detail)
        return started


def _detail(incident: Mapping[str, Any]) -> dict[str, Any]:
    return dict(incident["detail"] or {})
