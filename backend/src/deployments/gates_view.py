# SPDX-License-Identifier: Apache-2.0
"""G1 to G8 of a run, for whoever watches it.

A run has one stage for each step of its plan, however many those are. The eight gates are the same for every run, so they
show at one glance how far it is. G4 to G6 lie inside a delivery: building, delivering, and watching it come up. G8 is the
repair, which has a turn only when another gate fails.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

GATES: Final = (
    ("G1", "Blueprint", "Read the project as it is now"),
    ("G2", "Files", "Write the files of the plan"),
    ("G3", "Consistency", "Check that everything fits together"),
    ("G4", "Build", "Build what is delivered"),
    ("G5", "Deliver", "Bring it to where it runs"),
    ("G6", "Start", "Watch it come up"),
    ("G7", "Verification", "Look at whether it really runs"),
    ("G8", "Repair", "Find out why something failed and correct it"),
)

#: What a log line says about where a delivery is. The newest line that says something counts.
_AT: Final = (
    ("G6", re.compile(r"watching it start|asking https?:|waiting for|healthy|it runs|^running:|DEPLOYING|verif", re.I)),
    ("G5", re.compile(r"carrying out the plan|sending |^starting |to the registry|applying|: Creating|Creation complete|Container .* (?:Creat|Start)|publish|uploading|deployment created", re.I)),
    ("G4", re.compile(r"building|\[docker\]|pulling|fetching the providers|working out|looking up what|BUILDING|INITIALIZING", re.I)),
)  # fmt: skip
#: Where a delivery stopped, by the phase it reports.
_STOPPED: Final[Mapping[str, str]] = {
    "infrastructure apply": "G5",
    "infrastructure state": "G5",
    "image delivery": "G5",
    "container start": "G5",
    "website": "G5",
    "values": "G5",
    "start": "G6",
}
_REPAIRING: Final = re.compile(
    r"^(?:Reading the exact error|Reading the whole project|Read \d+ files and found|Keeping in mind|Thinking|Cause:|Repairing|"
    r"Writing |The files passed|To correct:|A second engineer|The AI provider is busy|The limit of your AI key|The key's limit)"
)
_DELIVERS: Final = re.compile(r"^(?:deliver_\d+|vercel_deploy|github_release|G4_|G5_|G6_)")


def gates_of(
    stages: Sequence[Any], *, run_status: str, lines: Sequence[tuple[str, str]] = (), repairs: Sequence[str] = ()
) -> list[dict[str, Any]]:
    """`lines` are the newest log lines with their stage, the newest first. `repairs` are how each repair ended."""
    by_gate = {str(s.gate_id): s for s in stages if s.gate_id}
    deliveries = [s for s in stages if _DELIVERS.match(str(s.stage_name))]
    state = {g: _state(by_gate[g].status) if g in by_gate else "pending" for g in ("G1", "G2", "G3", "G7")}
    # A place that failed is history while the next one is being delivered.
    at_work = next((s for s in stages if s.status in ("running", "cancelling")), None) or next(
        (s for s in stages if s.status in ("failed", "cancelled")), None
    )
    now = next((line for stage, line in lines if at_work is not None and stage == at_work.stage_name), "")
    repairing = run_status == "running" and bool(_REPAIRING.match(now))

    state |= _delivery(deliveries, at_work, lines)
    if repairing and at_work is not None:
        # What is being repaired has failed, and is not running at the moment.
        for gate, found in state.items():
            if found == "running":
                state[gate] = "failed"
    worked = sum(1 for one in repairs if one == "repaired")
    if repairing:
        state["G8"] = "running"
    elif run_status == "failed" and any(found == "failed" for found in state.values()):
        state["G8"] = "failed" if repairs else "pending"
    else:
        state["G8"] = "succeeded" if worked else "pending"
    if run_status in {"failed", "cancelled", "rolled_back"}:
        state = {g: "skipped" if found == "pending" and g != "G8" else found for g, found in state.items()}
    told = {"G8": f"{worked} repair{'s' if worked != 1 else ''} so far" if worked else "Not needed so far"}
    return [
        {"id": gate, "name": name, "what": what, "status": state[gate], "note": told.get(gate, "")}
        for gate, name, what in GATES
    ]


def _state(status: str) -> str:
    return {"cancelling": "running", "cancelled": "skipped", "waiting": "pending"}.get(status, status)


def _delivery(deliveries: Sequence[Any], at_work: Any, lines: Sequence[tuple[str, str]]) -> dict[str, str]:
    order = ("G4", "G5", "G6")
    if not deliveries or all(s.status == "pending" for s in deliveries):
        return dict.fromkeys(order, "pending")
    if all(s.status == "succeeded" for s in deliveries):
        return dict.fromkeys(order, "succeeded")
    if at_work not in deliveries and any(s.status == "succeeded" for s in deliveries):
        return dict.fromkeys(order, "succeeded")  # some places have it, and those are looked at now
    if at_work is None or at_work not in deliveries:
        stopped = any(s.status in ("skipped", "cancelled") for s in deliveries)
        return dict.fromkeys(order, "skipped" if stopped else "pending")
    where = "G4"
    details = at_work.stage_metadata if isinstance(at_work.stage_metadata, Mapping) else {}
    if at_work.status == "failed" and details.get("phase"):
        where = _STOPPED.get(str(details["phase"]), "G4")
    else:
        for stage, line in lines:
            if stage == at_work.stage_name and (gate := next((g for g, words in _AT if words.search(line)), None)):
                where = gate
                break
    return {
        gate: "succeeded" if gate < where else _state(at_work.status) if gate == where else "pending" for gate in order
    }
