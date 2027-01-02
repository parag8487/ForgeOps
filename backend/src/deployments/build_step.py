# SPDX-License-Identifier: Apache-2.0
"""The build of a run, as a step of its own.

A place builds what it runs itself, so no stage is called "build". Somebody who watches wants to see it all the same: it takes
the longest. Nothing here is estimated. When it began and ended stands in the log, and Docker says of every step of a build
which one of how many it is.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final

from ..core.where_it_is import runs_by_itself, stage_of

#: The kinds of steps whose image or website is built on the user's computer. Vercel builds on its own side.
BUILDS: Final = frozenset({"docker", "compose", "cloudflare", "kubernetes", "helm", "opentofu"})

#: The lines that say something about a build, in the words of the database: only these are read.
ABOUT_A_BUILD: Final = (
    r"^(pulling |building |starting |making the website|sending the finished|applying |installing the release)"
    r"|^\[docker\] #[0-9]+ (\[[^]]*[0-9]+/[0-9]+\]|DONE|CACHED|ERROR)"
)
_BEGINS: Final = re.compile(r"^(?:pulling|building) ")
_BUILDS: Final = re.compile(r"^building ")
_ENDS: Final = re.compile(r"^(?:starting |making the website|sending the finished|applying |installing the release)")
_STEP: Final = re.compile(r"^\[docker\] #(\d+) \[(?:([^\]]*?) )?(\d+)/(\d+)\]")
_BROKE: Final = re.compile(r"^\[docker\] #\d+ ERROR")
_FINISHED: Final = re.compile(r"^\[docker\] #(\d+) (?:DONE|CACHED)")


def building_stage(steps: Sequence[Mapping[str, Any]], stages: Sequence[Any]) -> Any | None:
    """The first delivery that builds something here. What builds after it shows at its own place."""
    by_name = {str(one.stage_name): one for one in stages}
    if "G4_build" in by_name:
        return None  # a run from before, which has the step itself
    for number, step in enumerate(steps, start=1):
        if runs_by_itself(step) and step.get("kind") in BUILDS and (stage := by_name.get(stage_of(step, number))):
            return stage
    return None


def build_of(stage: Any, lines: Sequence[tuple[str, datetime]]) -> dict[str, Any] | None:
    """`lines` are those of `ABOUT_A_BUILD` of this stage, the oldest first. None when nothing was built."""
    began: datetime | None = None
    ended: datetime | None = None
    known: dict[str, tuple[str, int]] = {}
    sizes: dict[str, int] = {}
    finished: set[tuple[str, int]] = set()
    broke = False
    for line, at in lines:
        if _BEGINS.match(line):
            if began is None or ended is not None:
                began, ended = at, None
            if _BUILDS.match(line):
                # After a repair it is built again, and that one counts.
                known, sizes, finished, broke = {}, {}, set(), False
        elif began is not None and ended is None and _ENDS.match(line):
            ended = at
        elif _BROKE.match(line):
            broke = True
        elif step := _STEP.match(line):
            if broke:
                # The network had failed, and the same build is tried once more.
                known, sizes, finished, broke = {}, {}, set(), False
            number, name, which, of = step.groups()
            known[number] = (name or "", int(which))
            sizes[name or ""] = int(of)
        elif (done := _FINISHED.match(line)) and done[1] in known:
            finished.add(known[done[1]])

    state = str(stage.status)
    if began is None:
        if state == "succeeded":
            return None
        status = "failed" if state == "failed" else "pending"
    elif ended is not None or state == "succeeded":
        status = "succeeded"
    elif state in {"failed", "cancelled", "rolled_back"}:
        status = "failed" if state == "failed" else "cancelled"
    elif broke:
        # The delivery goes on while the files are repaired. What is being repaired has failed.
        status = "failed"
    else:
        status = "running"
    if began is None and status == "failed":
        return None  # it ended before anything was built
    steps = sum(sizes.values())
    # With every step done the image is still written, so it is not whole before it has ended.
    far = min(99, round(100 * len(finished) / steps)) if steps else 0
    return {
        "stage": str(stage.stage_name),
        "status": status,
        "progress_pct": 100 if status == "succeeded" else far,
        "started_at": began.isoformat() if began else None,
        "completed_at": (end.isoformat() if (end := ended or stage.completed_at) else None)
        if status not in {"running", "pending"}
        else None,
    }
