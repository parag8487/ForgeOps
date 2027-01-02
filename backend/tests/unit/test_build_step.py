# SPDX-License-Identifier: Apache-2.0
"""The build of a run is read from what Docker said, and never guessed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from src.deployments.build_step import build_of, building_stage

T0 = datetime(2027, 1, 1, 21, 0, 36, tzinfo=UTC)
STEPS = ["pulling nginx:alpine-slim", "building forgeops/shop:1 from Dockerfile"]
HALF = [
    "[docker] #5 [builder 1/6] FROM docker.io/library/node:22-alpine",
    "[docker] #5 DONE 0.0s",
    "[docker] #6 [builder 2/6] WORKDIR /app",
    "[docker] #6 CACHED",
    "[docker] #7 [stage-1 1/2] FROM docker.io/library/nginx:alpine-slim",
    "[docker] #7 DONE 0.1s",
    "[docker] #8 DONE 0.1s",
    "[docker] #9 [builder 3/6] COPY package.json package-lock.json ./",
    "[docker] #9 DONE 0.0s",
    "[docker] #10 [builder 4/6] RUN npm ci",
]


def _stage(status: str = "running", name: str = "deliver_1") -> Any:
    ended = T0 + timedelta(seconds=90) if status not in {"running", "pending"} else None
    return SimpleNamespace(stage_name=name, status=status, completed_at=ended)


def _said(*lines: str) -> list[tuple[str, datetime]]:
    return [(line, T0 + timedelta(seconds=i)) for i, line in enumerate(lines)]


def test_it_is_as_far_as_docker_says() -> None:
    build = build_of(_stage(), _said(*STEPS, *HALF))
    assert build is not None
    # Four of eight: three of the six of the builder and one of the two of the image that runs.
    assert (build["status"], build["progress_pct"]) == ("running", 50)
    assert build["started_at"] == T0.isoformat() and build["completed_at"] is None


def test_it_has_ended_when_the_container_is_started() -> None:
    lines = _said(*STEPS, *HALF, "starting portfolio")
    build = build_of(_stage(), lines)
    assert build is not None and (build["status"], build["progress_pct"]) == ("succeeded", 100)
    assert build["completed_at"] == lines[-1][1].isoformat()


def test_a_repair_builds_again_from_the_beginning() -> None:
    again = build_of(_stage(), _said(*STEPS, *HALF, STEPS[1], *HALF[:2]))
    assert again is not None and (again["status"], again["progress_pct"]) == ("running", 17)


def test_it_fails_where_the_delivery_stopped_in_the_middle_of_it() -> None:
    failed = build_of(_stage("failed"), _said(*STEPS, *HALF, "[docker] #10 ERROR: process did not complete"))
    assert failed is not None and failed["status"] == "failed" and failed["progress_pct"] == 50
    later = build_of(_stage("failed"), _said(*STEPS, *HALF, "starting portfolio"))
    assert later is not None and later["status"] == "succeeded", "the container failed, and not its build"


def test_nothing_is_shown_that_did_not_happen() -> None:
    waiting = build_of(_stage("pending"), [])
    assert waiting is not None and waiting["status"] == "pending" and waiting["progress_pct"] == 0
    assert build_of(_stage("succeeded"), []) is None, "a version that was kept is not built again"
    assert build_of(_stage("failed"), []) is None


def test_only_a_place_that_builds_here_has_one() -> None:
    steps = [
        {"kind": "vercel", "title": "Vercel"},
        {"kind": "cloudflare", "title": "Pages"},
        {"kind": "github", "title": "x"},
    ]
    stages = [_stage(name=name) for name in ("G3_consistency", "vercel_deploy", "deliver_2", "github_release")]
    assert building_stage(steps, stages).stage_name == "deliver_2"  # type: ignore[union-attr]
    assert building_stage(steps[:1], stages) is None
    assert building_stage(steps, [*stages, _stage(name="G4_build")]) is None, "older runs have the step themselves"


def test_it_has_failed_while_the_files_are_repaired_and_runs_again_after_that() -> None:
    error = "[docker] #10 ERROR: process did not complete successfully: exit code: 1"
    repairing = build_of(_stage(), _said(*STEPS, *HALF, error))
    assert repairing is not None and repairing["status"] == "failed", "the delivery still runs, and its build does not"
    again = build_of(_stage(), _said(*STEPS, *HALF, error, STEPS[1]))
    assert again is not None and (again["status"], again["progress_pct"]) == ("running", 0)
    # The network had failed: the same build once more, without being announced.
    retried = build_of(_stage(), _said(*STEPS, *HALF, error, *HALF[:2]))
    assert retried is not None and (retried["status"], retried["progress_pct"]) == ("running", 17)
