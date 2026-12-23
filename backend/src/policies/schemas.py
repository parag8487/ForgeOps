# SPDX-License-Identifier: Apache-2.0
"""What the Policies page sends and gets."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core.rule_port import Situation
from .opa import PROJECT_PARAMETER_KEYS

MAX_RULE_CHARS = 20_000


def _known_parameters(value: dict[str, Any]) -> dict[str, Any]:
    """Refused rather than dropped: a misspelled `blocked_days` would be kept, look as if it counted, and restrict nothing."""
    unknown = sorted(set(value) - set(PROJECT_PARAMETER_KEYS))
    if unknown:
        raise ValueError(
            f"unknown policy parameter(s): {', '.join(unknown)}. "
            f"The governance bundle reads only: {', '.join(PROJECT_PARAMETER_KEYS)}."
        )
    return value


class PolicyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    #: What it does, in plain words.
    description: str = Field(default="", max_length=2000)
    #: Empty for one that only gives values to ForgeOps' own rules.
    rego_rules: str = Field(default="", max_length=MAX_RULE_CHARS)
    enabled: bool = True
    #: Values for ForgeOps' own rules, such as the weekdays on which nothing is deployed.
    parameters: dict[str, Any] = Field(default_factory=dict)

    @field_validator("parameters")
    @classmethod
    def _only_keys_the_bundle_reads(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _known_parameters(value)


class PolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    rego_rules: str | None = Field(default=None, max_length=MAX_RULE_CHARS)
    enabled: bool | None = None
    parameters: dict[str, Any] | None = None

    @field_validator("parameters")
    @classmethod
    def _only_keys_the_bundle_reads(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if value is None else _known_parameters(value)


class PolicyRead(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID | None
    tenant_id: uuid.UUID | None
    name: str
    description: str
    engine: str
    rego_rules: str
    enabled: bool
    parameters: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class PolicyPage(BaseModel):
    """Newest first. `next_cursor` fetches the next page, and is None on the last one."""

    policies: list[PolicyRead]
    next_cursor: str | None = None


class FileFate(BaseModel):
    path: str = Field(min_length=1, max_length=500)
    action: Literal["create", "update", "delete"] = "update"


class Example(BaseModel):
    """One situation a rule is tried in, given the way a person would tell it."""

    operation: str = Field(max_length=64)
    environment: str | None = Field(default=None, max_length=64)
    now: datetime | None = None
    files: list[FileFate] = Field(default_factory=list, max_length=50)
    role: Literal["admin", "developer", "viewer"] = "developer"

    def situation(self, now: datetime) -> Situation:
        return Situation(
            operation=self.operation,
            environment=self.environment or None,
            now=(self.now or now).isoformat(),
            files=tuple((one.path, one.action) for one in self.files),
            role=self.role,
        )


class TryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rego_rules: str = Field(max_length=MAX_RULE_CHARS)
    examples: list[Example] = Field(min_length=1, max_length=20)


class Tried(BaseModel):
    #: allow, deny, require_approval or require_second_person. None when the rule says nothing, which counts as a refusal.
    decision: str | None
    reason: str = ""


class TryResult(BaseModel):
    answers: list[Tried]
