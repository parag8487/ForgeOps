# SPDX-License-Identifier: Apache-2.0
"""What is said of a command whose agent never answered. One place, so that whoever reads it later knows it for what it is:
nothing is wrong with the project, and no model has to be asked why."""

from __future__ import annotations

from typing import Final

AGENT_WENT_AWAY: Final = (
    "The agent that was running this command disconnected before reporting a result (it was restarted, closed, or lost its "
    "connection). Nothing was confirmed -- reconnect the agent and run it again."
)
_NO_RESULT: Final = "No result arrived from the agent within "


def no_result_within(minutes: int) -> str:
    return (
        f"{_NO_RESULT}{minutes} minutes; the agent stops any command after 45. Nothing was confirmed -- run it again."
    )


def silence_in(text: str) -> str | None:
    """The sentence above that is in `text`, or None when the agent did answer."""
    return next((line for line in text.splitlines() if line.startswith((AGENT_WENT_AWAY, _NO_RESULT))), None)
