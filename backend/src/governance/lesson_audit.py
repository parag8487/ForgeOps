# SPDX-License-Identifier: Apache-2.0
"""The one writer of an audit record about a lesson that becomes a rule, or stops being one.

In `governance/` for the reason `device_audit.py` gives: only this package may append to the audit log. It takes what was
decided and not a draft, so it cannot write anything else.
"""

from __future__ import annotations

import uuid
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from ..audit.writer import AuditDraft, AuditWriter
from ..auth.principal import Principal

_ACTIONS: Final = {"agreed": "lesson_rule_agreed", "refused": "lesson_rule_refused"}


class LessonRuleAudit:
    """Satisfies `core.lessons.RuleDecisions`."""

    def __init__(self, *, writer: AuditWriter) -> None:
        self._writer = writer

    async def decided(
        self, session: AsyncSession, *, lesson_id: uuid.UUID, decision: str, rule: str, by: Principal
    ) -> None:
        """Say who decided what, in the transaction that changes the lesson."""
        draft = AuditDraft(
            action=_ACTIONS[decision],
            resource_kind="lesson",
            resource_id=str(lesson_id),
            reason=rule,
            outcome="allowed",
            actor_kind="user",
            actor_user_id=by.user_id,
            tenant_id=by.tenant_id,
        )
        await self._writer.append(session, draft)
