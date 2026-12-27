# SPDX-License-Identifier: Apache-2.0
"""G1 to G8, for a run at any moment of its life."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from src.deployments.gates_view import gates_of


def _stage(name: str, status: str, gate: str | None = None, **metadata: Any) -> Any:
    return SimpleNamespace(stage_name=name, gate_id=gate, status=status, stage_metadata=metadata)


def _run(delivery: str, seven: str = "pending", **metadata: Any) -> list[Any]:
    return [
        _stage("G1_blueprint", "succeeded", "G1"),
        _stage("G2_artifact", "succeeded", "G2"),
        _stage("G3_consistency", "succeeded", "G3"),
        _stage("deliver_1", delivery, None, **metadata),
        _stage("G7_verification", seven, "G7"),
    ]


def _short(gates: list[dict[str, Any]]) -> str:
    return " ".join(
        {"succeeded": "ok", "pending": "-", "running": ">", "failed": "x", "skipped": "."}[g["status"]] for g in gates
    )


def _at(*lines: str) -> list[tuple[str, str]]:
    return [("deliver_1", line) for line in lines]


def test_there_are_always_eight_in_their_order() -> None:
    gates = gates_of([], run_status="pending")
    assert [g["id"] for g in gates] == [f"G{n}" for n in range(1, 9)] and _short(gates) == "- - - - - - - -"


def test_a_delivery_is_at_the_gate_its_log_is_at() -> None:
    running = {"run_status": "running"}
    assert (
        _short(gates_of(_run("running"), lines=_at("[docker] #10 RUN npm install"), **running)) == "ok ok ok > - - - -"
    )
    assert _short(gates_of(_run("running"), lines=_at("aws_lb.web: Creating..."), **running)) == "ok ok ok ok > - - -"
    assert _short(gates_of(_run("running"), lines=_at("asking https://x"), **running)) == "ok ok ok ok ok > - -"
    done = _run("succeeded", "succeeded")
    assert _short(gates_of(done, run_status="succeeded")) == "ok ok ok ok ok ok ok -"


def test_a_failure_stands_at_its_gate_and_the_repair_beside_it() -> None:
    """The owner's run of 2026-12-27: two failed builds, one repair that was made and one that was given up."""
    repairing = gates_of(
        _run("running"), run_status="running", lines=_at("Thinking: Resolving", "image build failed: x")
    )
    assert _short(repairing) == "ok ok ok x - - - >"
    failed = _run("failed", "skipped", phase="image build")
    ended = gates_of(failed, run_status="failed", repairs=["repaired", "stopped"])
    assert _short(ended) == "ok ok ok x . . . x" and ended[-1]["note"] == "1 repair so far"
    assert _short(gates_of(_run("failed", phase="start"), run_status="failed")) == "ok ok ok ok ok x . -"
    healed = gates_of(_run("succeeded", "succeeded"), run_status="succeeded", repairs=["repaired"])
    assert healed[-1]["status"] == "succeeded"


def test_one_that_was_stopped_shows_what_was_done() -> None:
    assert (
        _short(gates_of(_run("cancelled"), run_status="cancelled", lines=_at("pulling node"))) == "ok ok ok . . . . -"
    )


def test_the_gates_follow_the_place_that_is_being_delivered_and_not_the_one_that_failed() -> None:
    def places(first: str, second: str, seven: str = "pending") -> list[Any]:
        run = _run(first, seven, phase="image build")
        return [*run[:4], _stage("vercel_deploy", second), run[4]]

    now = [("vercel_deploy", "Vercel cloud build progress: state is 'BUILDING'")]
    assert _short(gates_of(places("failed", "running"), run_status="running", lines=now)) == "ok ok ok > - - - -"
    assert _short(gates_of(places("failed", "succeeded", "running"), run_status="running")) == "ok ok ok ok ok ok > -"
    assert _short(gates_of(places("failed", "succeeded", "succeeded"), run_status="failed")) == "ok ok ok x . . ok -"
