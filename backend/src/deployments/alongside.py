# SPDX-License-Identifier: Apache-2.0
"""Vercel builds on its own computers, so it does not wait for what is built on the user's.

A run delivers to one place after the other. Docker and Cloudflare Pages are both built by the agent, on one computer, and would
only slow each other down. What goes to GitHub goes last, because a repair on the way may still change the files. Vercel needs
neither the computer nor the other places: it begins with the first place, and its result is there when its turn comes.

It works in a session of its own, because two things cannot share one. Nothing else of the run knows about it: the result is
judged, repaired and written down at its turn, as if it had been done then.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from ..core.where_it_is import is_a_delivery
from .autonomous_models import AutonomousDeployment

logger = logging.getLogger(__name__)

ALONGSIDE: Final = "vercel_deploy"
#: How often it is looked whether somebody cancelled the run while it is waited for.
_LOOK_SECONDS: Final = 2.0
#: How long a cancelled one has to tell Vercel and to write down how it ended.
_TO_STOP_SECONDS: Final = 30.0


class Alongside:
    """The one delivery that runs beside the others, or none."""

    def __init__(self) -> None:
        self._task: asyncio.Task[Any] | None = None
        self._context: dict[str, Any] = {}

    def candidate(self, stages: Sequence[Any], at: int) -> Any:
        """The stage that can begin now, when the run is at its first delivery and that one is for another place."""
        now = stages[at]
        if self._task is not None or not is_a_delivery(str(now.stage_name)) or now.stage_name == ALONGSIDE:
            return None
        return next(
            (one for one in stages[at + 1 :] if one.stage_name == ALONGSIDE and one.status in ("pending", "waiting")),
            None,
        )

    def start(
        self,
        run_id: Any,
        context: dict[str, Any],
        deliver: Callable[[AsyncSession, Any, dict[str, Any]], Awaitable[Any]],
    ) -> None:
        self._context = {**context, "stage_name": ALONGSIDE}
        sessionmaker = context["sessionmaker"]

        async def work() -> Any:
            async with sessionmaker() as session:
                run = await session.get(AutonomousDeployment, run_id)
                result = await deliver(session, run, self._context)
                await session.commit()
                return result

        self._task = asyncio.create_task(work(), name="vercel-alongside")

    def has(self, stage_name: str) -> bool:
        return self._task is not None and stage_name == ALONGSIDE

    async def result(self, cancelled: Callable[[], Awaitable[bool]]) -> Any:
        """What came of it. An error in it is raised here, and is treated like an error of a stage that ran by itself."""
        task = self._task
        assert task is not None
        while not task.done():
            await asyncio.wait({task}, timeout=_LOOK_SECONDS)
            if not task.done() and await cancelled():
                await self.stop()
                break
        self._task = None
        if task.cancelled():
            raise RuntimeError("The delivery to Vercel was stopped.")
        return task.result()

    async def files_changed(self) -> None:
        """A repair changed the files, so what was delivered beside it is not what the project is now. It is done again at its
        turn. Waited for, because two deliveries to one place must not overtake each other."""
        if (task := self._task) is not None:
            await asyncio.wait({task})
            if not task.cancelled() and task.exception() is not None:
                logger.info("the delivery beside the others failed and is done again: %s", task.exception())
            self._task = None

    async def stop(self) -> None:
        """The run ends. It gets the time to end Vercel's side, and is not left behind."""
        if (task := self._task) is None:
            return
        self._context["cancellation_requested"] = True
        await asyncio.wait({task}, timeout=_TO_STOP_SECONDS)
        if not task.done():
            task.cancel()
        with contextlib.suppress(BaseException):
            await task


__all__ = ["ALONGSIDE", "Alongside"]
