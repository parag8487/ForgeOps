# SPDX-License-Identifier: Apache-2.0
"""The agent and the server come to the same decision about the same question (FR-38, Q-06).

They are two programs. The server asks an OPA server over HTTP. The agent has OPA's Go package built in and evaluates the
bundle it was given, without a network. A different version, a bundle that loads differently, or a function only one of
them has would show here first.

Nothing is made up for the comparison: the OPA server loads the rules the way `docker-compose.yml` makes it, the bundle is
the one ForgeOps publishes, the question has the shape ForgeOps sends, and the agent's side is its own evaluator, which
`agent/cmd/evalhelper` makes callable.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from src.core.rule_port import CHANGES
from src.policies.bundle import PolicyBundleService
from src.policies.opa import GOVERNANCE_DECISION_PATH, governance_input

from .capability import require_capability
from .opa_server import GOVERNANCE_POLICY_DIR, REPO_ROOT, opa_server

FRIDAY, WEDNESDAY = "2026-08-07T02:30:00Z", "2026-08-05T10:00:00Z"

#: What is asked, and the answer both have to give: one of every kind.
CASES: dict[str, tuple[dict[str, Any], str, str]] = {
    "nothing against it": ({}, "allow", "governance.allow"),
    "a day without deployments": (
        {"now": FRIDAY, "policy_parameters": {"timezone": "Asia/Kolkata", "blocked_weekdays": ["Friday"]}},
        "deny",
        "schedule.blocked_window",
    ),
    "a protected file": (
        {
            "items": [{"file_path": "services/web/package.json", "action": "update"}],
            "policy_parameters": {"protected_globs": ["**/package.json"]},
        },
        "deny",
        "paths.protected_path",
    ),
    "production": ({"environment": "prod"}, "require_approval", "approval.required"),
    "nobody said where": ({"environment": None}, "require_approval", "approval.required"),
    "documentation only": (
        {
            "environment": "prod",
            "items": [{"file_path": "docs/README.md", "action": "update"}],
            "policy_parameters": {"auto_approve_readme_only": True},
        },
        "allow",
        "exemption.readme_only",
    ),
    "a question without a subject": ({"operation": None}, "deny", "governance.malformed_input"),
}


def _question(**said: Any) -> dict[str, Any]:
    asked = {
        "operation": "changeset.apply",
        "now": WEDNESDAY,
        "environment": "dev",
        "items": [{"file_path": "src/index.ts", "action": "update"}],
        "project_id": str(uuid.uuid4()),
        "principal": {"kind": "user", "role": "developer"},
    }
    return governance_input(asked | said)


@pytest.fixture(scope="module")
def server() -> Iterator[httpx.Client]:
    with opa_server(GOVERNANCE_POLICY_DIR, preset_env=None) as url, httpx.Client(base_url=url, timeout=20) as client:
        yield client


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("bundle") / "bundle.tar.gz"
    path.write_bytes(PolicyBundleService(None, GOVERNANCE_POLICY_DIR).build().bundle)  # type: ignore[arg-type]
    return path


@pytest.fixture(scope="module")
def evaluator(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if (go := shutil.which("go")) is None:
        require_capability("agent_binary", "Go is not on PATH, and the agent's evaluator is built from its source")
    program = tmp_path_factory.mktemp("bin") / "evalhelper.exe"
    built = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [str(go), "build", "-o", str(program), "./cmd/evalhelper"],
        cwd=REPO_ROOT / "agent",
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stderr
    return program


def _agent(evaluator: Path, bundle: Path, question: dict[str, Any], *more: str) -> dict[str, Any]:
    asked = [str(evaluator), "-bundle", str(bundle), "-input", json.dumps(question), *more]
    said = subprocess.run(asked, capture_output=True, text=True)  # noqa: S603 - fixed argv, no shell
    assert said.returncode == 0, said.stdout + said.stderr
    return dict(json.loads(said.stdout.strip().splitlines()[-1]))


def _server(server: httpx.Client, question: dict[str, Any]) -> dict[str, Any]:
    answer = server.post(GOVERNANCE_DECISION_PATH, json={"input": question})
    answer.raise_for_status()
    return dict(answer.json()["result"])  # a missing result is an undefined document, which is a failure and no answer


@pytest.mark.parametrize("name", CASES)
def test_both_come_to_the_answer_that_is_right(name: str, server: httpx.Client, evaluator: Path, bundle: Path) -> None:
    asked, result, rule = CASES[name]
    question = _question(**asked)
    expected = _server(server, question)
    assert (expected["result"], expected["rule"]) == (result, rule), expected
    said = _agent(evaluator, bundle, question)
    assert "error" not in said and said["decision"] == expected


_PATHS = ("src/index.ts", "package.json", "web/package.json", "README.md", "docs/README.md", "infra/main.tf")
_QUESTIONS = st.fixed_dictionaries(
    {
        "operation": st.sampled_from(sorted(CHANGES)),
        "now": st.sampled_from([FRIDAY, WEDNESDAY, "2026-08-09T23:30:00Z", "yesterday", None]),
        "environment": st.sampled_from(["dev", "staging", "prod", "production", None]),
        "items": st.lists(
            st.fixed_dictionaries(
                {"file_path": st.sampled_from(_PATHS), "action": st.sampled_from(["create", "update", "delete"])}
            ),
            max_size=3,
        ),
        "blast_radius": st.sampled_from([None, {"verdict": "allow"}, {"verdict": "warn"}, {}]),
        "policy_parameters": st.fixed_dictionaries(
            {},
            optional={
                "timezone": st.sampled_from(["", "UTC", "Asia/Kolkata", "America/Los_Angeles"]),
                "blocked_weekdays": st.lists(st.sampled_from(["Monday", "Wednesday", "Friday", "Sunday"]), max_size=3),
                "blocked_operations": st.lists(st.sampled_from(sorted(CHANGES)), max_size=3),
                "blocked_window": st.fixed_dictionaries(
                    {}, optional={"start_hour": st.integers(0, 12), "end_hour": st.integers(13, 24)}
                ),
                "protected_globs": st.lists(st.sampled_from(["**/package.json", "infra/**", "*.md"]), max_size=2),
                "auto_approve_readme_only": st.booleans(),
            },
        ),
    }
)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(asked=_QUESTIONS)
def test_they_agree_about_whatever_is_asked(
    asked: dict[str, Any], server: httpx.Client, evaluator: Path, bundle: Path
) -> None:
    question = _question(**asked)
    assert _agent(evaluator, bundle, question)["decision"] == _server(server, question), question


def test_an_agent_with_another_bundle_refuses(evaluator: Path, bundle: Path) -> None:
    """Its rules are not the ones the server decided with, so its answer would mean nothing."""
    said = _agent(evaluator, bundle, _question(), "-expected-digest", "sha256:another")
    assert said["decision"]["result"] == "deny" and said["error"], said
