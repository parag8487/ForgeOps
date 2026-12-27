# SPDX-License-Identifier: Apache-2.0
"""Refuses a deployment that cannot work, before anything is built, and says what to do instead.

What is looked at is in `core.feasibility`. Here it is asked for by the two ways a deployment starts.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from typing import Final

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.principal import Principal
from ..core.errors import ProblemException, problem
from ..core.feasibility import check_plan
from ..core.plan_contract import DeliveryStep
from ..core.plan_store import PlanState

logger = logging.getLogger(__name__)

#: What makes a deployment hopeless. A missing agent or login has a check of its own where it is needed.
_HOPELESS: Final = frozenset({"another-platform", "closed-in-aws", "aws-sign-in", "no-cloudflare", "old-agent"})


async def refuse_the_impossible(
    request: Request,
    session: AsyncSession,
    principal: Principal,
    *,
    plan: PlanState,
    steps: Sequence[DeliveryStep],
    environment_id: uuid.UUID | None,
) -> None:
    verdict = await check_plan(
        session, plan=plan, steps=steps, environment_id=environment_id, user_id=principal.user_id
    )
    if verdict.look_again is not None and (look := getattr(request.app.state, "look_at_account", None)) is not None:
        # AWS may have opened it in the meantime, or the user has signed in again. Asking takes seconds, a build minutes.
        try:
            await look(plan.project_id, verdict.look_again, request, principal, session)
        except ProblemException as refused:
            logger.info("preflight: the account could not be looked at again: %s", refused.problem.title)
        verdict = await check_plan(
            session, plan=plan, steps=steps, environment_id=environment_id, user_id=principal.user_id
        )
    if hopeless := [one for one in verdict.obstacles if one.code in _HOPELESS]:
        raise problem(
            "deployment-impossible",
            detail="This cannot work as it is, so nothing was started. " + " ".join(one.text() for one in hopeless),
            errors=[{"message": one.text(), "code": one.code} for one in hopeless],
        )
