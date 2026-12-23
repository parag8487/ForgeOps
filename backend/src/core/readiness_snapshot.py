# SPDX-License-Identifier: Apache-2.0
"""The readiness score a plan is made from, computed the way the readiness page computes it, so the two agree."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from .index_evidence import load_index_evidence
from .readiness import ReadinessEngine, apply_ignore_globs


async def readiness_snapshot(
    session: AsyncSession, *, project_id: uuid.UUID, settings: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """Score, level, categories and every check, or None when the project has never been scanned."""
    evidence = await load_index_evidence(session, project_id=project_id)
    ignore_globs = settings.get("ignore_globs") if isinstance(settings, Mapping) else None
    result = ReadinessEngine().evaluate(
        evidence.model_copy(update={"paths": apply_ignore_globs(evidence.paths, ignore_globs)})
    )
    if not result.indexed:
        return None
    return {
        "score": result.overall_score,
        "level": result.level,
        "evaluated_paths": result.evaluated_paths,
        "categories": result.breakdown.model_dump(),
        "checks": [
            {
                "id": check.id,
                "category": check.category,
                "passed": check.passed,
                "points": check.points,
                "max_points": check.max_points,
                "found": check.found or check.evidence,
                "why": check.why_it_matters,
                "remedy": check.remedy,
                "path": check.evidence if check.passed else "",
                "line": check.line,
                "needed": check.needed,
                "not_needed_because": check.not_needed_because,
            }
            for check in result.checks
        ],
    }
