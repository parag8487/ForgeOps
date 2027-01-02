# SPDX-License-Identifier: Apache-2.0
"""Whether an agent is connected. Every page, the engineer and every check before a deployment ask here.

The agent reports every 30 seconds. Six places had each decided for themselves how old the last report may be, and two of them
had said 30 seconds: so a connected agent was "not connected" for a moment at the end of every half minute, on the page of a
run and, worse, in the check before a deployment.

An agent is connected until its connection ends, and the server notes that moment. A connection that is only replaced, because
the network was away for a second, is no end: it gets a few seconds to come back. Without a word from either side it counts as
gone after the time in which three reports should have come.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final

#: Three reports. The same time after which the server itself gives a silent connection up.
CONNECTED_SECONDS: Final = 90
#: How long an agent may take to come back before anybody is told that it is gone.
COMING_BACK_SECONDS: Final = 12


def connected_sql(alias: str = "") -> str:
    """The condition for a row of `agent_devices`. It needs no parameters, so it can stand in any query."""
    a = f"{alias}." if alias else ""
    return (
        f"({a}status = 'active' AND {a}last_seen >= now() - interval '{CONNECTED_SECONDS} seconds' "
        f"AND ({a}session_ended_at IS NULL OR {a}session_ended_at < {a}last_seen "
        f"OR {a}session_ended_at > now() - interval '{COMING_BACK_SECONDS} seconds'))"
    )


def is_connected(last_seen: Any, session_ended_at: Any = None, *, now: datetime | None = None) -> bool:
    """The same for a row that was read already."""
    seen, ended, now = _moment(last_seen), _moment(session_ended_at), now or datetime.now(UTC)
    # Exactly at the limit still counts, and a report that is a blink older is not another answer.
    if seen is None or int((now - seen).total_seconds()) > CONNECTED_SECONDS:
        return False
    return ended is None or ended < seen or (now - ended).total_seconds() < COMING_BACK_SECONDS


def _moment(value: Any) -> datetime | None:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


__all__ = ["COMING_BACK_SECONDS", "CONNECTED_SECONDS", "connected_sql", "is_connected"]
