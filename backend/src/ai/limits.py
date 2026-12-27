# SPDX-License-Identifier: Apache-2.0
"""Which models have used up what their key allows, for everybody who wonders why it takes long or does not go on.

A free Google key allows 20 requests a day for each model. ForgeOps then asks the next model, which nobody saw, and in the end
said that the provider was "busy". Several processes ask models, so this stands in Redis, and it forgets by itself.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from ..core.model_port import SpentLimit, spent_limits

logger = logging.getLogger(__name__)

_KEY: Final = "forgeops:ai:limits"
#: How long a limit is believed when the provider does not say when it ends.
_UNKNOWN_HOURS: Final = 1


class ModelLimits:
    def __init__(self, redis: Any) -> None:
        self._redis = redis

    async def heard(self, reasons: Sequence[str]) -> None:
        """Keep what a refused call said. A notice that cannot be kept must not disturb the work."""
        try:
            for one in spent_limits(reasons):
                until = datetime.now(UTC) + timedelta(hours=one.hours or _UNKNOWN_HOURS)
                told = {"requests": one.requests, "back_at": until.isoformat() if one.hours else None}
                await self._redis.hset(_KEY, one.model, json.dumps({**told, "until": until.isoformat()}))
                await self._redis.expire(_KEY, 60 * 60 * 26)
        except Exception as error:  # noqa: BLE001 - see above
            logger.info("a reached limit could not be kept: %s", type(error).__name__)

    async def answered(self, model: str) -> None:
        """A model that answers has no limit in its way, whatever was said before."""
        try:
            await self._redis.hdel(_KEY, model)
        except Exception as error:  # noqa: BLE001 - see above
            logger.info("a limit could not be forgotten: %s", type(error).__name__)

    async def forget(self) -> None:
        """Another key has limits of its own."""
        try:
            await self._redis.delete(_KEY)
        except Exception as error:  # noqa: BLE001 - see above
            logger.info("the limits could not be forgotten: %s", type(error).__name__)

    async def reached(self) -> list[dict[str, Any]]:
        try:
            kept = await self._redis.hgetall(_KEY)
        except Exception as error:  # noqa: BLE001 - see above
            logger.info("the limits could not be read: %s", type(error).__name__)
            return []
        now = datetime.now(UTC)
        found: list[dict[str, Any]] = []
        for name, value in (kept or {}).items():
            known = json.loads(value)
            if datetime.fromisoformat(known["until"]) > now:
                model = name.decode() if isinstance(name, bytes) else str(name)
                found.append({"model": model, "requests": known.get("requests"), "back_at": known.get("back_at")})
        return sorted(found, key=lambda one: str(one["model"]))


__all__ = ["ModelLimits", "SpentLimit"]
