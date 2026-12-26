# SPDX-License-Identifier: Apache-2.0
"""The approval-time half of a deployment's lifecycle.

TWO TRANSITIONS, AND ONLY THE SECOND EXISTED
--------------------------------------------
A deployment row is written `pending_approval` by `DeploymentService.request`, from the chokepoint's verdict
at REQUEST time. `DeploymentSettler` then writes the terminal status from the agent's report. Between them
nothing moved the row: approval minted the authority, delivered the signed envelope, and left the row saying
a human had not decided yet.

WHAT THAT COST. Every read of the deployment reported it as waiting: the §2.3 timeline, the logs -- whose
own docstring notes that a `pending_approval` deployment shows an empty log an operator reads as "nothing
happened" -- and `rollback_target`, which looks for a deployment that actually went out. The
criterion-3 E2E spec found it from the outside: it approved the change set, waited four minutes, and the row
never left `pending_approval`, so the failure that files an incident never occurred.

It is the same shape as the three defects already recorded in this codebase: `DeploymentService.complete`
with no production caller, `record_command_result`'s unreachable failure branch, and `evaluate_policy`'s
unsupplied argument. **A status written from a verdict needs a listener for the verdict CHANGING, not only
for its first value.**
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class DeploymentDispatcher:
    """Advances the deployment a change set carried from `pending_approval` to `applying`.

    Satisfies `governance.chokepoint.ChangeSetDispatcher`. Named for what it does at the transition rather
    than for the caller, because the same hook serves approval and the explicit deliver route -- both mint
    and send, and both mean the deployment is now in flight.
    """

    async def dispatched(self, session: AsyncSession, *, change_set_id: uuid.UUID) -> None:
        """Move the deployment this change set carries into `applying`.

        SCOPED BY STATUS, NOT ONLY BY CHANGE SET. `WHERE status = 'pending_approval'` makes this idempotent
        and refuses to reopen a settled row: a redelivery of an already-completed change set must not drag a
        `failed` deployment back into `applying`, which would make the timeline claim a second attempt that
        never happened. `_OPEN_STATUSES` in the service exists for the same reason on the other side.

        A change set carrying no deployment updates nothing and is not an error -- most change sets are
        generated artifacts, not deployments, and this hook runs for all of them.

        This runs before the command is sent, so a deployment that does not know its change set yet is told here. An
        agent may answer at once, and an answer to a command no deployment knows is taken up by nobody. It is told last, and
        its status stays what it is: if the command cannot be sent, the deployment has not begun.
        """
        await session.execute(
            text(
                "UPDATE deployments SET status = 'applying' WHERE change_set_id = :cs AND status = 'pending_approval'"
            ),
            {"cs": change_set_id},
        )
        await session.execute(
            text(
                "UPDATE deployments d SET change_set_id = c.id FROM change_sets c WHERE c.id = :cs "
                "AND d.project_id = c.project_id AND CAST(d.id AS text) = c.operation_args->>'deployment_id' "
                "AND d.change_set_id IS DISTINCT FROM c.id AND d.status IN ('planned', 'pending_approval')"
            ),
            {"cs": change_set_id},
        )

    async def turned_down(self, session: AsyncSession, *, change_set_id: uuid.UUID) -> None:
        """A deployment nobody agreed to is over. It would wait for ever otherwise, and so would a run that follows it."""
        await session.execute(
            text(
                "UPDATE deployments SET status = 'discarded', completed_at = now() "
                "WHERE change_set_id = :cs AND status = 'pending_approval'"
            ),
            {"cs": change_set_id},
        )
