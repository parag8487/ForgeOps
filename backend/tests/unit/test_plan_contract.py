# SPDX-License-Identifier: Apache-2.0
"""The plan both modes share: which files, with what in them, delivered how."""

from __future__ import annotations

import pytest
from src.core.plan_contract import (
    DeliverySettings,
    DeliveryStep,
    Detail,
    ImageBuild,
    PlannedFile,
    files_in_brief,
    included_files,
    missing_files,
    path_problem,
    steps_that_can_run,
)


@pytest.mark.parametrize(
    "path",
    [
        "Dockerfile",
        "deploy/api.Dockerfile",
        ".github/workflows/ship.yml",
        "services/api/Dockerfile",
        "infra/aws/main.tf",
        "src/health.ts",
        ".env.example",
    ],
)
def test_any_name_inside_the_project_is_allowed(path: str) -> None:
    assert path_problem(path) is None


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "../outside",
        "a/../../b",
        "C:/windows/x",
        "C:\\x",
        ".env",
        "config/.env.production",
        "certs/server.pem",
        ".git/config",
        "",
        "dir/",
        "a\nb",
    ],
)
def test_a_path_that_leaves_the_project_or_holds_secrets_is_refused_with_a_reason(path: str) -> None:
    assert path_problem(path)


def _file(path: str, include: bool = True) -> PlannedFile:
    return PlannedFile(
        path=path,
        action="create",
        purpose="p",
        because="b",
        include=include,
        details=[Detail(id="healthcheck", label="Health check", why="w", recommended=True, on=False)],
    )


def test_only_the_files_the_user_kept_are_included() -> None:
    assert [f.path for f in included_files([_file("a"), _file("b", include=False)])] == ["a"]


def test_the_prompt_is_the_source_of_truth_for_which_files_are_written() -> None:
    brief = (
        "## Goal\nShip it.\n\n## Files\n\n### `Dockerfile`\nMulti-stage.\n\n### deploy/stack.yaml — the stack\n- two services\n\n"
        "## Rules\n### Not a file\nNothing else.\n"
    )
    assert files_in_brief(brief) == {"Dockerfile": "Multi-stage.", "deploy/stack.yaml": "the stack\n- two services"}


def test_a_brief_without_a_files_section_names_none() -> None:
    assert files_in_brief("Just make it work.") == {}


def test_a_delivery_step_names_the_files_it_uses() -> None:
    step = DeliveryStep(
        kind="docker",
        title="Run it on this machine",
        what_happens="Builds the image and starts one container.",
        files=["deploy/web.Dockerfile"],
        settings=DeliverySettings(context=".", container_port=4100, host_port=4100, health_path="/healthz"),
    )
    assert step.model_dump()["settings"]["container_port"] == 4100
    with pytest.raises(ValueError):
        DeliverySettings(container_port=99999)


def test_a_step_whose_file_was_switched_off_cannot_run() -> None:
    compose = DeliveryStep(kind="compose", title="Compose it", files=["deploy/compose.yaml"])
    cluster = DeliveryStep(
        kind="kubernetes",
        title="Roll it out",
        files=["k8s/app.yaml"],
        settings=DeliverySettings(images=[ImageBuild(name="shop:1", dockerfile="Dockerfile")]),
    )
    infra = DeliveryStep(kind="opentofu", title="Create the server", settings=DeliverySettings(directory="infra"))
    off = [
        _file("deploy/compose.yaml", include=False),
        _file("Dockerfile", include=False),
        _file("infra/main.tf", include=False),
        _file("k8s/app.yaml"),
    ]
    assert missing_files(compose, off) == ["deploy/compose.yaml"]
    assert missing_files(cluster, off) == ["Dockerfile"]
    assert missing_files(infra, off) == ["infra/main.tf"]
    assert steps_that_can_run([compose, cluster, infra], off) == []

    kept = [_file("deploy/compose.yaml", include=False).model_copy(update={"action": "replace"})]
    assert missing_files(compose, kept) == [], "the project's own version is still there"
    assert steps_that_can_run([compose], kept) == [compose]
