# SPDX-License-Identifier: Apache-2.0
"""Whether deployments get better: how many ran at the first attempt, and how many repairs the others took.

Read from the deployments themselves, so nothing has to be collected and nothing can be forgotten.
"""

from __future__ import annotations

import math
import uuid
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

#: With fewer on either side, a difference says more about the projects than about the lessons.
ENOUGH: Final = 10
MONTHS: Final = 6

# One line for each step of a plan that was carried out: how often it failed before it ran, and whether it ever did. What
# stopped before it came to the files says nothing about the files.
_STEPS: Final = """
WITH tried AS (
    SELECT d.plan_id, coalesce(d.delivery->>'title', '') AS step, d.created_at,
           d.status = 'applied' AND d.healthy IS TRUE AS ran,
           d.status IN ('failed', 'degraded') AS failed
    FROM deployments d
    WHERE d.plan_id IS NOT NULL AND d.tenant_id IS NOT DISTINCT FROM :tenant
      AND d.status IN ('applied', 'failed', 'degraded', 'rolled_back')
      AND coalesce(d.delivery->>'destroy', 'false') <> 'true'
      AND NOT coalesce(d.report, '{}'::jsonb) ? 'destroys'
      AND coalesce(d.report->>'phase', '') NOT IN ('docker', 'tool', 'account', 'infrastructure state')
), first_run AS (
    SELECT plan_id, step, min(created_at) FILTER (WHERE ran) AS at, min(created_at) AS began FROM tried GROUP BY 1, 2
)
SELECT f.began, f.at IS NOT NULL AS ran,
       (SELECT count(*) FROM tried t WHERE t.plan_id = f.plan_id AND t.step = f.step AND t.failed
          AND (f.at IS NULL OR t.created_at < f.at)) AS failures,
       EXISTS (SELECT 1 FROM lesson_events e WHERE e.plan_id = f.plan_id AND e.kind = 'given') AS taught
FROM first_run f
"""


def more_than_chance(good: int, of: int, good_without: int, of_without: int) -> bool:
    """Whether two shares differ by more than chance explains, by Newcombe's 95 % interval, which holds for few cases too."""
    if min(of, of_without) < ENOUGH:
        return False
    (low, high), (low_without, high_without) = _range(good, of), _range(good_without, of_without)
    share, share_without = good / of, good_without / of_without
    difference = share - share_without
    down = math.hypot(share - low, high_without - share_without)
    up = math.hypot(high - share, share_without - low_without)
    return difference - down > 0 or difference + up < 0


def _range(good: int, of: int, z: float = 1.96) -> tuple[float, float]:
    """Between which shares the true one lies with 95 % certainty (Wilson)."""
    share, square = good / of, z * z
    middle = (share + square / (2 * of)) / (1 + square / of)
    half = z * math.sqrt(share * (1 - share) / of + square / (4 * of * of)) / (1 + square / of)
    return middle - half, middle + half


def _summed(rows: list[Any]) -> dict[str, Any]:
    ran = [row for row in rows if row.ran]
    return {
        "deployments": len(rows),
        "ran": len(ran),
        "at_the_first_attempt": sum(1 for row in ran if not row.failures),
        "repairs_each": round(sum(int(row.failures) for row in ran) / len(ran), 2) if ran else None,
    }


async def measured(session: AsyncSession, *, tenant_id: uuid.UUID | None) -> dict[str, Any]:
    """The same figures for everything, with lessons and without, and month by month."""
    rows = list((await session.execute(text(_STEPS), {"tenant": tenant_id})).all())
    taught, untaught = [r for r in rows if r.taught], [r for r in rows if not r.taught]
    with_, without = _summed(taught), _summed(untaught)
    months = sorted({f"{row.began:%Y-%m}" for row in rows})[-MONTHS:]
    return {
        "all": _summed(rows),
        "with_lessons": with_,
        "without_lessons": without,
        "comparable": min(len(taught), len(untaught)) >= ENOUGH,
        "more_than_chance": more_than_chance(
            with_["at_the_first_attempt"],
            with_["deployments"],
            without["at_the_first_attempt"],
            without["deployments"],
        ),
        "enough": ENOUGH,
        "months": [{"month": one, **_summed([r for r in rows if f"{r.began:%Y-%m}" == one])} for one in months],
    }
