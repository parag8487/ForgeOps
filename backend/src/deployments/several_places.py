# SPDX-License-Identifier: Apache-2.0
"""One run, several places: what goes on when one of them does not work, and what the next try leaves alone."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from ..core.places import place_of
from ..core.project_dossier import project_fingerprint
from ..core.where_it_is import in_words, is_a_delivery, places_of, stage_of
from .autonomous_service import plan_steps

# ─── one place does not stop the others ───────────────────────────────────────


def _place_by_stage(run: Any) -> dict[str, str]:
    """The place each delivery stage belongs to. Steps of one place build on each other, and places do not."""
    found = {}
    for number, step in enumerate(plan_steps(run), start=1):
        place = place_of(str(step.get("kind")))
        found[stage_of(step, number)] = place.id if place is not None else str(step.get("kind"))
    return found


def did_not_work(stages: Sequence[Any]) -> list[Any]:
    """The deliveries that failed, in a run that went on without them."""
    return [one for one in stages if one.status == "failed" and is_a_delivery(str(one.stage_name))]


def the_others(run: Any, stages: Sequence[Any], failed: Any) -> list[Any]:
    """The deliveries to other places that have worked or are still to come. Empty when this was the last hope."""
    places = _place_by_stage(run)
    if (own := places.get(str(failed.stage_name))) is None:
        return []
    return [
        one
        for one in stages
        if one.status in ("succeeded", "pending", "waiting") and places.get(str(one.stage_name), own) != own
    ]


def same_place_after(run: Any, stages: Sequence[Any], failed: Any) -> list[Any]:
    places = _place_by_stage(run)
    own = places.get(str(failed.stage_name))
    return [
        one
        for one in stages
        if one.position > failed.position
        and one.status in ("pending", "waiting")
        and places.get(str(one.stage_name)) == own
    ]


def how_it_ended(run: Any, stages: Sequence[Any]) -> str:
    places = places_of(plan_steps(run), stages)
    wrong = sum(1 for one in places if one["state"] == "failed")
    what = f"{wrong} of {len(places)} places did not work" if wrong < len(places) else "None of the places worked"
    return f"{what}.\n{in_words(places)}"


# ─── trying again ─────────────────────────────────────────────────────────────


async def remember_the_files(session: AsyncSession, run: Any) -> None:
    """Which state of the project was delivered, so that the next try knows whether anything is different."""
    if not isinstance(session, AsyncSession):
        return
    now = await project_fingerprint(session, project_id=run.project_id)
    run.configuration = {**(run.configuration or {}), "delivered": now}
    flag_modified(run, "configuration")


async def still_there(session: AsyncSession, run: Any, stage: Any) -> dict[str, Any] | None:
    """What an earlier try has delivered here, when that is still exactly what would be delivered now."""
    before = (run.configuration or {}).get("already") or {}
    known = (before.get("stages") or {}).get(stage.stage_name)
    if not known or not before.get("files") or not isinstance(session, AsyncSession):
        return None
    if await project_fingerprint(session, project_id=run.project_id) != before["files"]:
        return None
    taken_down = await session.execute(
        text(
            "SELECT 1 FROM deployments WHERE project_id = :p AND (delivery ->> 'destroy')::boolean AND created_at > "
            "(SELECT created_at FROM autonomous_deployments WHERE id = :r) LIMIT 1"
        ),
        {"p": run.project_id, "r": run.parent_run_id},
    )
    return None if taken_down.first() else dict(known)
