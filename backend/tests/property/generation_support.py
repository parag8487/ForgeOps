# SPDX-License-Identifier: Apache-2.0
"""A model that answers as it is told, and an order to write files for, shared by the generation properties."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from src.core.model_port import ModelCompletion
from src.core.plan_contract import PlannedFile
from src.core.project_dossier import ProjectFile, build_dossier
from src.generation.service import GenerationOutcome, GenerationService, WritingOrder

CLEAN_REVIEW = json.dumps({"findings": []})


class Model:
    """`answer` gets each instruction and returns the raw text of the reply."""

    tier_name = "test"
    model_name = "test"
    pinned_endpoint_id = None

    def __init__(self, answer: Callable[[str], str]) -> None:
        self._answer = answer
        self.instructions: list[str] = []

    async def complete(self, *, prompt: str, **options: Any) -> ModelCompletion:
        self.instructions.append(str(prompt))
        text = CLEAN_REVIEW if options.get("json_output") else self._answer(str(prompt))
        if options.get("on_token") is not None and not options.get("json_output"):
            await options["on_token"](text)
        return ModelCompletion(ok=True, served_from="provider", content=text)

    @property
    def writings(self) -> int:
        return sum(1 for i in self.instructions if "<<<FILE" in i)


def order_for(paths: Sequence[str], files: dict[str, str] | None = None) -> WritingOrder:
    project = files or {"main.py": "print('hi')\n"}
    return WritingOrder(
        brief="## Goal\nRun it.",
        files=tuple(PlannedFile(path=p, purpose="p") for p in paths),
        dossier=build_dossier(name="p", files=[ProjectFile(p, len(b), p, b) for p, b in project.items()]),
    )


async def written(model: Model, order: WritingOrder, **options: Any) -> tuple[GenerationOutcome, list[str]]:
    async def no_wait(_seconds: float) -> None:
        return None

    outcome = GenerationOutcome(run_id=uuid.uuid4())
    service = GenerationService(model=model, sleep=no_wait, **options)  # type: ignore[arg-type]
    return outcome, [frame async for frame in service.write(order, outcome=outcome)]


def block(path: str, body: str) -> str:
    return f"<<<FILE {path}>>>\n{body}\n<<<END>>>\n"
