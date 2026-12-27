# SPDX-License-Identifier: Apache-2.0
"""What a rule is that an organisation writes itself, for the engineer who writes one and the domain that keeps them.

A rule is Rego that answers one question: may this happen? It can only make a decision stricter than ForgeOps' own rules.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol, runtime_checkable

#: What a rule may be asked about, in the words of a person. Looking at something is never asked about.
CHANGES: Final[dict[str, str]] = {
    "changeset.apply": "files are written into the project",
    "changeset.revert": "written files are taken back",
    "deployment.apply_manifests": "something is built and started with Docker, Compose, Kubernetes or Helm",
    "iac.apply": "infrastructure is created, changed or deleted with OpenTofu, in AWS or elsewhere",
    "github.publish": "files are committed to GitHub, or proposed as a pull request",
    "vercel.deploy": "the project is deployed to Vercel",
    "vercel.remove": "what ForgeOps has put on Vercel is removed there",
    "aws.action": "something in AWS is restarted, paused, started again or put back",
    "aws.prepare": "the bucket for OpenTofu's state is made in an AWS account",
    "aws.sign_in": "somebody signs in to AWS on the agent's computer",
    "tools.install": "ForgeOps installs OpenTofu for its own use",
    "docker.container_action": "a container is started, stopped, restarted or removed",
    "docker.image_action": "an image is built, pushed, scanned or removed",
    "kubernetes.workload_action": "a workload in a cluster is restarted, scaled, paused or deleted",
    "argocd.app_action": "Argo CD is told to synchronise or to go back",
    "devtools.run": "tests, a build or a migration of the project are run on the agent's computer",
    "repository.clone": "a repository is copied to the agent's computer",
}

#: Nothing against it, no, yes once somebody has agreed, yes once somebody else than the one who asks has agreed.
ANSWERS: Final = ("allow", "deny", "require_approval", "require_second_person")

FILE_ACTIONS: Final = ("create", "update", "delete")


@dataclass(frozen=True, slots=True)
class Situation:
    """One question a rule can be asked."""

    operation: str
    environment: str | None = None
    #: RFC 3339, in UTC.
    now: str = ""
    #: The files that are written, with what happens to each. Only `changeset.*` has any.
    files: tuple[tuple[str, str], ...] = ()
    #: The role of the person who asks.
    role: str = "developer"

    def payload(self) -> dict[str, Any]:
        """The question as the chokepoint asks it."""
        return {
            "operation": self.operation,
            "environment": self.environment,
            "now": self.now,
            "items": [{"file_path": path, "action": action} for path, action in self.files],
            "principal": {"kind": "user", "role": self.role},
        }


@dataclass(frozen=True, slots=True)
class RuleAnswer:
    #: One of `ANSWERS`. None when the rule says nothing about it, which counts as a refusal.
    decision: str | None
    reason: str = ""


class InvalidRuleError(ValueError):
    """This text cannot be a rule. Says what is wrong with it, and in which line."""


class RulesUnavailableError(RuntimeError):
    """OPA does not answer, so nothing can be said about a rule."""


@runtime_checkable
class RuleBookPort(Protocol):
    async def check(self, text: str) -> None:
        """Raise `InvalidRuleError` unless this can be in force: it compiles, reaches for nothing, and always has an answer."""
        ...

    async def try_out(self, text: str, situations: Sequence[Situation]) -> list[RuleAnswer]:
        """What it says in each of them, asked of the same engine that decides."""
        ...


def rule_of(row: Mapping[str, Any]) -> dict[str, str]:
    """A stored rule as a decision takes it along."""
    return {"name": str(row["name"]), "text": str(row["rego_rules"] or "")}
