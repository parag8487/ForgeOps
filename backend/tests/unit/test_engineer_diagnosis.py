# SPDX-License-Identifier: Apache-2.0
"""A failure is diagnosed from its exact words, with the whole project and what was already tried."""

from __future__ import annotations

import json
from typing import Any

import pytest
from src.core.project_dossier import ProjectDossier, ProjectFile, build_dossier
from src.core.silent_agent import AGENT_WENT_AWAY, no_result_within
from src.engineer.diagnosis import Failure, diagnosis_problems, failure_from_report, repair_situation
from src.engineer.service import Engineer
from src.engineer.thinking import Abilities

from tests import synthetic_secrets

from .test_engineer_checks import SERVER
from .test_engineer_service import Watcher, _plan
from .test_structured_output import ScriptedModel

ERROR = "#9 [4/5] RUN npm ci\n#9 0.9 npm error code EUSAGE\n#9 0.9 npm error The `npm ci` command can only install with an existing package-lock.json\n"
GOOD = {
    "what_happened": "The image could not be built.",
    "cause": "npm ci needs a lockfile and the build context has none.",
    "log_quote": "can only install with an existing package-lock.json",
    "sure": "certain",
    "changes": [{"path": "Dockerfile", "why": "Copy package-lock.json before npm ci"}],
}


@pytest.fixture
def dossier() -> ProjectDossier:
    return build_dossier(
        name="shop",
        files=[
            ProjectFile("server.js", len(SERVER), "h1", SERVER),
            ProjectFile("Dockerfile", 9, "h2", "FROM x\nRUN npm ci\n"),
            ProjectFile("secrets.yaml", 9, "h3", "x", redacted=True),
        ],
    )


FAILURE = Failure(phase="image build", text=ERROR, files=["Dockerfile"])


async def test_the_engineer_gets_the_exact_error_the_project_and_what_was_tried(dossier: ProjectDossier) -> None:
    model = ScriptedModel(json.dumps(GOOD))
    plan = _plan(history=[{"cause": "wrong port", "changes": [{"path": "Dockerfile", "why": "EXPOSE 4100"}]}])
    result = await Engineer(model).diagnose(
        dossier=dossier, plan=plan, failure=FAILURE, abilities=Abilities(), watcher=Watcher()
    )
    prompt = model.prompts[0]
    assert ERROR.strip() in prompt
    assert SERVER.strip() in prompt and "FROM x\nRUN npm ci" in prompt
    assert "wrong port" in prompt and "DID NOT SOLVE IT" in prompt
    assert result.value.changes[0].path == "Dockerfile"


async def test_a_diagnosis_has_to_quote_something_that_is_in_the_log(dossier: ProjectDossier) -> None:
    invented = {**GOOD, "log_quote": "ECONNREFUSED 127.0.0.1:5432"}
    model = ScriptedModel(json.dumps(invented), json.dumps(GOOD))
    await Engineer(model).diagnose(
        dossier=dossier, plan=_plan(), failure=FAILURE, abilities=Abilities(), watcher=Watcher()
    )
    assert "not in the error output" in model.prompts[1]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"changes": [], "user_must": []}, "neither"),
        ({"changes": [{"path": "../x", "why": "wrong place"}]}, "cannot be written"),
        ({"changes": [{"path": "secrets.yaml", "why": "rewrite it"}]}, "secret"),
    ],
)
def test_a_diagnosis_nobody_can_act_on_is_sent_back(dossier: ProjectDossier, change: dict[str, Any], said: str) -> None:
    from src.engineer.diagnosis import Diagnosis

    assert any(said in p for p in diagnosis_problems(Diagnosis.model_validate({**GOOD, **change}), FAILURE, dossier))


def test_something_only_the_user_can_do_is_a_complete_answer(dossier: ProjectDossier) -> None:
    from src.engineer.diagnosis import Diagnosis

    value = Diagnosis.model_validate({**GOOD, "changes": [], "user_must": ["Start Docker Desktop."]})
    assert diagnosis_problems(value, FAILURE, dossier) == []


@pytest.mark.parametrize("said", [AGENT_WENT_AWAY, no_result_within(50)])
async def test_a_cause_that_is_known_costs_no_question(dossier: ProjectDossier, said: str) -> None:
    """Seen live: the agent was closed in the middle, and a model was "certain" that a distribution had taken too long."""
    model = ScriptedModel()
    result = await Engineer(model).diagnose(
        dossier=dossier,
        plan=_plan(),
        failure=failure_from_report({"error": said, "images": {"app": "x"}}, files=["infra/main.tf"]),
        abilities=Abilities(),
        watcher=Watcher(),
    )
    assert model.prompts == [] and result.value.sure == "certain"
    assert not result.value.changes and "forgeops-agent run" in result.value.user_must[0]
    assert result.value.log_quote == said


@pytest.mark.parametrize("phase", ["docker", "tool", "account", "infrastructure state"])
async def test_what_the_agent_says_before_it_comes_to_the_files_is_the_whole_story(
    dossier: ProjectDossier, phase: str
) -> None:
    said = "Docker is not running on this computer, and the code has to be built with it."
    model = ScriptedModel()
    report = {"phase": phase, "error": said, "output": "error during connect"}
    result = await Engineer(model).diagnose(
        dossier=dossier,
        plan=_plan(),
        failure=failure_from_report(report, files=["infra/main.tf"]),
        abilities=Abilities(),
        watcher=Watcher(),
    )
    assert model.prompts == [] and result.value.what_happened == said and not result.value.changes


async def test_what_is_corrected_for_them_is_not_left_to_the_user(dossier: ProjectDossier) -> None:
    """Seen live: "Only you can do this: update the file", above the button that updates it."""

    async def left(*steps: str, **more: Any) -> list[str]:
        model = ScriptedModel(json.dumps({**GOOD, "user_must": steps, **more}))
        result = await Engineer(model).diagnose(
            dossier=dossier, plan=_plan(), failure=FAILURE, abilities=Abilities(), watcher=Watcher()
        )
        return list(result.value.user_must)

    theirs = "Sign in to the registry that holds the base image."
    assert await left("Update the Dockerfile so that it copies the lockfile.", "Make sure the order is right.") == []
    assert await left("Update the Dockerfile.", theirs) == [theirs]
    assert await left("Start Docker Desktop.", changes=[]) == ["Start Docker Desktop."]


def test_a_report_becomes_the_failure_with_nothing_left_out() -> None:
    report = {
        "phase": "container start",
        "error": "compose up failed",
        "invocation": "docker compose up -d",
        "output": "line one\nline two",
        "workloads": [
            {"name": "shop-1", "ready": False, "detail": "exited (1)"},
            {"name": "db", "ready": True, "detail": "running"},
        ],
        "logs": {"shop-1": "Error: DATABASE_URL is required"},
        "files": ["ops/stack.yaml"],
    }
    failure = failure_from_report(report, files=["other"])
    for part in (
        "compose up failed",
        "docker compose up -d",
        "line two",
        "shop-1: exited (1)",
        "DATABASE_URL is required",
    ):
        assert part in failure.text
    assert failure.phase == "container start" and failure.files == ["ops/stack.yaml"]
    assert "db: running" not in failure.text  # only what is wrong


def test_infrastructure_that_was_made_and_a_program_that_does_not_start_is_a_failure_like_any_other() -> None:
    """Seen live: here `applied` is a yes, and not a list as it is in a cluster. "Find out why" ended with an error of its own."""
    said = 'no pg_hba.conf entry for host "10.0.1.4", no encryption'
    report = {
        "kind": "opentofu",
        "applied": True,
        "phase": "start",
        "error": "web: tasks failed to start.",
        "logs": {"web": said},
    }
    failure = failure_from_report(report, files=["infra/main.tf"])
    assert failure.phase == "start" and failure.files == ["infra/main.tf"]
    assert "tasks failed to start" in failure.text and said in failure.text


def test_a_very_long_log_keeps_its_end_and_a_secret_never_survives() -> None:
    key = synthetic_secrets.github_token("b")
    failure = failure_from_report(
        {"error": "x", "output": "start\n" + "noise\n" * 20_000 + f"token {key}\nthe real reason"}, files=[]
    )
    assert "the real reason" in failure.text and key not in failure.text
    assert len(failure.text) < 45_000


def test_the_repair_is_told_the_error_the_cause_and_the_earlier_attempts() -> None:
    history = [
        {"cause": "wrong port", "changes": [{"path": "Dockerfile", "why": "EXPOSE"}], "failure": "old error"},
        {**GOOD, "failure": ERROR},
    ]
    text = repair_situation(history)
    assert ERROR.strip() in text and GOOD["cause"] in text and "wrong port" in text


#: What stopped the owner's own deployment on 2026-12-27, as the agent sent it.
WEBPACK = """[docker] #12 [builder 6/6] RUN npm run build
[docker] #12 42.98 Failed to compile.
[docker] #12 42.98 ./node_modules/ably/build/ably.js
[docker] #12 42.98 Module parse failed: 'super' keyword outside a method (310:16)
[docker] #12 42.98 File was processed with these loaders:
[docker] #12 ERROR: process "/bin/sh -c npm run build" did not complete successfully: exit code: 1
image build failed: the image web could not be built from Dockerfile"""


async def test_a_quote_without_the_numbers_before_each_line_is_a_quote(dossier: ProjectDossier) -> None:
    failure = Failure(phase="image build", text=WEBPACK, files=["Dockerfile"])
    copied = (
        "./node_modules/ably/build/ably.js\nModule parse failed: 'super' keyword outside a method (310:16)\n"
        + "x" * 500
    )
    model = ScriptedModel(json.dumps(GOOD | {"log_quote": copied}))
    result = await Engineer(model).diagnose(
        dossier=dossier, plan=_plan(), failure=failure, abilities=Abilities(), watcher=Watcher()
    )
    assert len(model.prompts) == 1, "nobody is asked again for the form of a quote"
    assert result.value.log_quote.splitlines()[1] == "Module parse failed: 'super' keyword outside a method (310:16)"
    assert result.value.sure == "certain"


async def test_a_right_repair_is_not_thrown_away_for_its_quote(dossier: ProjectDossier) -> None:
    failure = Failure(phase="image build", text=WEBPACK, files=["Dockerfile"])
    model = ScriptedModel(*[json.dumps(GOOD | {"log_quote": "webpack could not read a file"})] * 3)
    result = await Engineer(model).diagnose(
        dossier=dossier, plan=_plan(), failure=failure, abilities=Abilities(), watcher=Watcher()
    )
    assert len(model.prompts) == 3 and result.value.changes[0].path == "Dockerfile"
    assert result.value.log_quote == "image build failed: the image web could not be built from Dockerfile"
    assert result.value.sure == "likely", "what it was read from is not known, so it is no longer certain"
    # One that nobody could act on is still refused.
    from src.engineer.service import EngineerError

    nothing = ScriptedModel(*[json.dumps(GOOD | {"changes": [], "log_quote": "made up words"})] * 3)
    with pytest.raises(EngineerError):
        await Engineer(nothing).diagnose(
            dossier=dossier, plan=_plan(), failure=failure, abilities=Abilities(), watcher=Watcher()
        )
