# SPDX-License-Identifier: Apache-2.0
"""What a run does next, decided from its plan. The whole journey is in `tests/integration/test_automatic_runs.py`."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from src.deployments.autonomous_service import build_stage_graph, plan_steps, runs_by_itself
from src.deployments.plan_delivery import _new_lines, continue_from, may_repair, repair_failure, same_error

STEPS = [
    {"kind": "opentofu", "title": "Create the server", "files": ["infra/main.tf"]},
    {"kind": "docker", "title": "Run it", "files": ["Dockerfile"]},
    {"kind": "compose", "title": "Compose it", "files": ["compose.yaml"], "missing": ["compose.yaml"]},
    {"kind": "manual", "title": "Point the domain at it", "files": []},
    {"kind": "github", "title": "Commit it", "files": ["Dockerfile", ".github/workflows/ship.yml"]},
]


def _run(steps: list[dict[str, Any]] = STEPS) -> Any:
    return SimpleNamespace(configuration={"plan_steps": steps})


def _stages(run: Any) -> list[Any]:
    return [
        SimpleNamespace(stage_name=name, status="succeeded") for name, _ in build_stage_graph("plan", plan_steps(run))
    ]


def test_each_step_that_runs_by_itself_is_a_stage_and_keeps_the_plans_number() -> None:
    assert [s.stage_name for s in _stages(_run())] == [
        "G1_blueprint",
        "G2_artifact",
        "G3_consistency",
        "deliver_1",
        "deliver_2",
        "github_release",
        "G7_verification",
    ]
    assert [runs_by_itself(s) for s in STEPS] == [True, True, False, False, True]


@pytest.mark.parametrize(
    ("changed", "next_stage"),
    [
        (["Dockerfile"], "deliver_2"),
        (["infra/main.tf"], "deliver_1"),
        ([".github/workflows/ship.yml"], "github_release"),
        (["server.js"], "deliver_1"),  # part of the application, which every step so far has delivered
    ],
)
def test_after_a_repair_the_first_delivery_of_a_changed_file_is_repeated(changed: list[str], next_stage: str) -> None:
    run = _run()
    stages = _stages(run)
    failed = [s.stage_name for s in stages].index("github_release")
    assert stages[continue_from(run, stages, failed, changed)].stage_name == next_stage


async def test_a_repair_is_not_tried_for_what_only_the_user_can_do() -> None:
    session = SimpleNamespace()  # touched by nothing: no model is asked and nothing is stored
    repair = await repair_failure(
        session,  # type: ignore[arg-type]
        _run(),
        stage="deliver_1",
        details={"user_must": True},
        message="Approve the server first.",
        workspace_path=None,  # type: ignore[arg-type]
    )
    assert (repair.retry, repair.message) == (False, "Approve the server first.")


async def test_the_agents_output_is_passed_on_once_and_nonsense_is_ignored() -> None:
    said = ["Building", "Building", "Started"]
    messages = [{"data": json.dumps({"data": {"message": m}}).encode()} for m in said]
    messages[1:1] = [{"data": b"not json"}, {"data": None}, {"data": json.dumps({"data": {}}).encode()}]

    class Channel:
        async def get_message(self, **_: Any) -> Any:
            return messages.pop(0) if messages else None

    assert await _new_lines(Channel(), seconds=0.05) == ["Building", "Started"]


def test_one_error_is_repaired_three_times_and_progress_is_no_failure() -> None:
    first = same_error(
        "The image could not be built", {"output": "#14 29.21 Module parse failed: 'super' keyword (310:16)"}
    )
    again = same_error(
        "The image could not be built", {"output": "#15 31.07 Module parse failed: 'super' keyword (312:9)"}
    )
    other = same_error(
        "The image could not be built", {"output": "Error: 'ably' conflicts with serverExternalPackages"}
    )
    assert first == again != other and same_error("It broke in 12 s", None) == same_error("It broke in 9 s", {})
    assert may_repair([first, first], first) and not may_repair([first, first, first], first)
    assert may_repair([first, first, other], first), (
        "another error in between was a step forward, and is counted by itself"
    )
    assert not may_repair([str(n) for n in range(6)], other), "at some point somebody has to look"
