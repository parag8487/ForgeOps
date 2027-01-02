# SPDX-License-Identifier: Apache-2.0
"""An agent that is connected is never shown as gone because its report is a little late."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from src.core.agent_presence import CONNECTED_SECONDS, is_connected
from src.core.config import Settings

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)
SRC = Path(__file__).resolve().parents[2] / "src"


def _ago(seconds: float | None) -> datetime | None:
    return None if seconds is None else NOW - timedelta(seconds=seconds)


@pytest.mark.parametrize(
    ("last_report", "ended", "connected"),
    [
        (1, None, True),
        (30.4, None, True),  # the next report is just on its way: this was "not connected" for a moment, twice a minute
        (47, None, True),  # one came late, because the computer was busy
        (89, None, True),
        (91, None, False),
        (None, None, False),
        (20, 15, False),  # it was closed
        (20, 3, True),  # the network was away for a second, and it is coming back
        (2, 40, True),  # it came back
    ],
)
def test_who_is_connected(last_report: float | None, ended: float | None, connected: bool) -> None:
    assert is_connected(_ago(last_report), _ago(ended), now=NOW) is connected


def test_there_is_time_for_three_reports() -> None:
    interval = Settings.model_fields["heartbeat_interval_seconds"].default
    assert (
        CONNECTED_SECONDS >= 3 * interval
        and CONNECTED_SECONDS == Settings.model_fields["heartbeat_timeout_seconds"].default
    )


def test_nobody_decides_it_for_themselves() -> None:
    """Six places had each a number of their own. Whoever compares the last report with a time asks `agent_presence` instead."""
    own = re.compile(r"last_seen\s*>\s*now\(\)|last_seen\)\.total_seconds\(\)\s*<|heartbeat.*<=?\s*\d+\s*s\b", re.I)
    found = [
        f"{path.relative_to(SRC)}: {line.strip()}"
        for path in SRC.rglob("*.py")
        if path.name != "agent_presence.py"
        for line in path.read_text(encoding="utf-8").splitlines()
        if own.search(line)
    ]
    assert found == []
