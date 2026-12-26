# SPDX-License-Identifier: Apache-2.0
"""A computer with an AWS login and an agent on it, as far as the server can see one.

Only the connection is played. What the agent answers is written the way it writes it: `internal/cloud` and
`internal/executor/infrastructure.go` are run against a simulated AWS in their own tests.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import text

ACCOUNT = "123456789012"
DIGEST = "d" * 64
SEEN: dict[str, Any] = {
    "account": ACCOUNT,
    "arn": f"arn:aws:iam::{ACCOUNT}:user/sam",
    "who": "the user sam",
    "root": False,
    "region": "eu-central-1",
    "region_from": "login",
    "regions": [
        {"name": "eu-central-1", "place": "Europe (Frankfurt)", "resources": 7, "compared": 1.18, "milliseconds": 21},
        {"name": "us-east-1", "place": "US East (N. Virginia)", "resources": 0, "compared": 1, "milliseconds": 104},
    ],
    "suggested": "eu-central-1",
    "domains": ["shop.example"],
    "default_vpc": "vpc-1",
    "clusters": [],
    "databases": [],
    "resources": [{"arn": "arn:aws:s3:::assets", "type": "s3:bucket", "region": "eu-central-1", "name": "assets"}],
    "resources_complete": False,
    "state_bucket": f"forgeops-state-{ACCOUNT}-eu-central-1",
    "state_ready": False,
    "prices": [{"what": "a load balancer", "unit": "month", "dollars": 19.71}],
    "not_allowed": [],
    "may_not": [],
}
MADE = [
    {"address": "aws_ecs_service.web", "type": "aws_ecs_service", "action": "create"},
    {"address": "aws_lb.web", "type": "aws_lb", "action": "create"},
]
NEW_VERSION = [
    {"address": "aws_ecs_task_definition.web", "type": "aws_ecs_task_definition", "action": "replace"},
    {"address": "aws_ecs_service.web", "type": "aws_ecs_service", "action": "update", "changes": ["task_definition"]},
]


def planned(*actions: dict[str, Any], monthly: float = 41.51, now: float | None = None, **more: Any) -> dict[str, Any]:
    """What `iac.plan` reports."""
    return {
        "kind": "opentofu",
        "directory": "infra",
        "plan_digest": DIGEST,
        "plan_had_changes": bool(actions),
        "actions": list(actions),
        "estimate": {"monthly": monthly, "monthly_most": monthly, "costs": [], "by_use": [], "not_priced": []},
        "monthly_now": now,
        "images": {"web": "123456789012.dkr.ecr.eu-central-1.amazonaws.com/shop/web:1"},
        "applied": False,
        "healthy": False,
    } | more


def applied(**more: Any) -> dict[str, Any]:
    """What `iac.apply` reports when everything runs. What was planned, and what it costs, is not said again."""
    return {
        "kind": "opentofu",
        "directory": "infra",
        "plan_digest": DIGEST,
        "plan_had_changes": True,
        "images": planned()["images"],
        "applied": True,
        "healthy": True,
        "resource_count": 11,
        "address": "https://shop.example",
        "workloads": [{"kind": "ecs_service", "name": "web", "ready": True}],
    } | more


class _Answer:
    def __init__(self, wire: dict[str, Any]) -> None:
        self._wire = wire

    async def result(self, timeout: float | None = None) -> dict[str, Any]:
        return self._wire


class Computer:
    """Keeps every command it was sent. A question is answered from `says`; anything else is answered by the test."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.commands: list[dict[str, Any]] = []
        #: What each operation is answered with: a report, or a function of the command's arguments. A string is a refusal.
        self.says: dict[str, Any] = {"aws.look": SEEN}

    async def send_command(self, *, device_id: uuid.UUID, command: Any) -> Any:
        wire = command.as_wire()
        self.commands.append(wire)
        said = self.says.get(wire["operation"])
        if isinstance(said, Callable):  # type: ignore[arg-type]
            said = said(wire["args"])
        if isinstance(said, str):
            return _Answer({"status": "failed", "output": json.dumps({"error": said})})
        return _Answer({"status": "ok", "output": json.dumps(said)}) if said is not None else None

    def sent(self, operation: str) -> list[dict[str, Any]]:
        return [c["args"] for c in self.commands if c["operation"] == operation]

    def last(self, operation: str) -> dict[str, Any]:
        return next(c for c in reversed(self.commands) if c["operation"] == operation)

    async def answers(self, status: str, report: Any, *, command: dict[str, Any] | None = None) -> None:
        """The end of the newest command, or of the one that is named, on the way the hub gives it to the server."""
        command_id = (command or self.commands[-1])["command_id"]
        async with self.app.state.sessionmaker() as session:
            change_set = (
                await session.execute(text("SELECT id FROM change_sets WHERE command_id = :c"), {"c": command_id})
            ).scalar_one_or_none()
        recorder, output = self.app.state.agent_hub._deps.results, json.dumps(report)  # noqa: SLF001 - the composed one
        if change_set is None:
            assert await recorder.record_read(command_id=command_id, status=status, output=output)
        else:
            await recorder.record(change_set_id=change_set, status=status, output=output)
