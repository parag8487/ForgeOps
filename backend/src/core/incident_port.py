# SPDX-License-Identifier: Apache-2.0
"""What the engineer needs from incidents, and what monitoring gives them. Phase 2 §2.11.

`engineer`, `incidents` and `monitoring` may not import each other, so what passes between them is declared here.
Neither method takes a query: `monitoring` decides which reviewed queries bear on an incident, and composes the tenant
into each of them.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    """One thing that was looked at, and whether it said anything.

    A source that did not answer is kept and shown like the others: a conclusion that was drawn without it has to say so.
    """

    kind: str
    reachable: bool
    #: A sentence for a person, shown as it is.
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Conclusion:
    """What caused an incident, where, and what puts it right."""

    problem: str
    location: str
    fix: str = ""


class MetricsEvidencePort(Protocol):
    async def incident_evidence(self, *, tenant_id: uuid.UUID | None) -> list[EvidenceRecord]:
        """The measurements that bear on almost any incident."""
        ...


class ConclusionRecorder(Protocol):
    async def record_conclusion(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        source: Mapping[str, str],
        conclusion: Conclusion | None,
        evidence: Sequence[EvidenceRecord],
        model: str,
    ) -> None:
        """Keep it with the incident that `source` is about, if there is one. None means that no cause was found."""
        ...
