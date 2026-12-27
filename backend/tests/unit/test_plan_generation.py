# SPDX-License-Identifier: Apache-2.0
"""A run writes exactly the approved files, corrects what the checks and the reviewer find, and fails honestly."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest
from src.core.model_port import ModelCompletion
from src.core.plan_contract import DeliverySettings, DeliveryStep, Detail, PlannedFile
from src.core.project_dossier import ProjectDossier, ProjectFile, build_dossier
from src.generation.gate import Finding
from src.generation.service import GenerationOutcome, GenerationService, WritingOrder

from .test_file_gate import DOCKERFILE, PACKAGE
from .test_structured_output import ScriptedModel

CLEAN = json.dumps({"findings": []})
STACK = "services:\n  shop:\n    build: .\n    ports: ['4100:4100']\n"


@pytest.fixture
def dossier() -> ProjectDossier:
    files = {"package.json": PACKAGE, "package-lock.json": "{}", "server.js": "app.listen(4100)\n"}
    return build_dossier(name="shop", files=[ProjectFile(p, len(b), p, b) for p, b in files.items()])


def _order(dossier: ProjectDossier, *paths: str, **more: Any) -> WritingOrder:
    return WritingOrder(
        brief="## Goal\nRun it.",
        files=tuple(PlannedFile(path=p, purpose="p", details=[Detail(id="h", label="Health")]) for p in paths),
        dossier=dossier,
        delivery=(
            DeliveryStep(kind="docker", title="t", files=["Dockerfile"], settings=DeliverySettings(context=".")),
        ),
        **more,
    )


def _answer(**files: str) -> str:
    return "\n".join(f"<<<FILE {path.replace('__', '.')}>>>\n{body}<<<END>>>" for path, body in files.items())


async def _no_wait(_seconds: float) -> None:
    return None


async def _run(
    model: Any, order: WritingOrder, **options: Any
) -> tuple[GenerationOutcome, list[tuple[str, dict[str, Any]]]]:
    outcome = GenerationOutcome(run_id=uuid.uuid4())
    events = []
    async for frame in GenerationService(model=model, sleep=_no_wait, **options).write(order, outcome=outcome):
        event, _, data = frame.partition("\n")
        events.append((event.removeprefix("event: "), json.loads(data.strip().removeprefix("data: "))))
    return outcome, events


async def test_exactly_the_approved_files_are_delivered(dossier: ProjectDossier) -> None:
    model = ScriptedModel(_answer(Dockerfile=DOCKERFILE, stack__yaml=STACK, extra__md="# nobody asked\n"), CLEAN)
    outcome, events = await _run(model, _order(dossier, "Dockerfile", "stack.yaml"))
    assert outcome.status == "accepted" and outcome.validation_passed
    assert [f.path for f in outcome.files] == ["Dockerfile", "stack.yaml"]
    assert outcome.files[0].content == DOCKERFILE
    assert outcome.dropped == ["extra.md"]
    assert outcome.iterations_used == 1
    assert "app.listen(4100)" in model.prompts[0] and "## Goal\nRun it." in model.prompts[0]
    tokens = [d for e, d in events if e == "token"]
    assert {d["path"] for d in tokens} == {"Dockerfile", "stack.yaml"}  # what is shown is what is kept
    assert "".join(d["text"] for d in tokens if d["path"] == "stack.yaml") == STACK
    assert ("progress", "thinking") in {(e, d.get("state")) for e, d in events}


async def test_only_the_file_that_was_wrong_is_written_again_and_it_is_told_why(dossier: ProjectDossier) -> None:
    broken = DOCKERFILE.replace("COPY server.js ./", "COPY app.js ./")
    model = ScriptedModel(_answer(Dockerfile=broken, stack__yaml=STACK), _answer(Dockerfile=DOCKERFILE), CLEAN)
    outcome, _ = await _run(model, _order(dossier, "Dockerfile", "stack.yaml"))
    assert outcome.status == "accepted" and outcome.iterations_used == 2
    assert "'app.js', which does not exist" in model.prompts[1]
    assert "<<<FILE Dockerfile>>>" in model.prompts[1] and "<<<FILE stack.yaml>>>" not in model.prompts[1]
    assert STACK.strip() in model.prompts[1]


async def test_a_slip_in_the_form_is_put_right_without_asking_again(dossier: ProjectDossier) -> None:
    network = 'resource "aws_lb" "web" { internal = false, name = "web" }\n'
    model = ScriptedModel(_answer(Dockerfile=DOCKERFILE, main__tf=network), CLEAN)
    outcome, _ = await _run(model, _order(dossier, "Dockerfile", "main.tf"))
    assert outcome.iterations_used == 1 and outcome.status == "accepted"
    assert outcome.files[1].content == 'resource "aws_lb" "web" {\n  internal = false\n  name = "web"\n}\n'


async def test_the_reviewer_can_send_a_file_back_but_only_with_a_line_that_is_in_it(dossier: ProjectDossier) -> None:
    review = json.dumps(
        {
            "findings": [
                {
                    "path": "Dockerfile",
                    "problem": "The health check was asked for",
                    "quote": "EXPOSE 4100",
                    "must_fix": True,
                },
                {"path": "Dockerfile", "problem": "invented", "quote": "this line is not there", "must_fix": True},
                {"path": "Dockerfile", "problem": "Could be smaller", "quote": "", "must_fix": False},
            ]
        }
    )
    better = DOCKERFILE.replace("EXPOSE 4100", "EXPOSE 4100\nHEALTHCHECK CMD node -e 1")
    model = ScriptedModel(_answer(Dockerfile=DOCKERFILE), review, _answer(Dockerfile=better))
    outcome, _ = await _run(model, _order(dossier, "Dockerfile"))
    assert outcome.files[0].content == better
    assert "The health check was asked for" in model.prompts[2] and "invented" not in model.prompts[2]
    assert {"path": "Dockerfile", "message": "Could be smaller"} in outcome.notes


async def test_nothing_canned_is_delivered_when_the_model_cannot_do_it(dossier: ProjectDossier) -> None:
    broken = DOCKERFILE.replace("COPY server.js ./", "COPY app.js ./")
    model = ScriptedModel(
        *[_answer(Dockerfile=broken, stack__yaml=STACK)], _answer(Dockerfile=broken), _answer(Dockerfile=broken)
    )
    outcome, _ = await _run(model, _order(dossier, "Dockerfile", "stack.yaml"))
    assert outcome.status == "failed" and not outcome.validation_passed and outcome.files == []
    assert "Dockerfile" in (outcome.failure_reason or "") and "app.js" in (outcome.failure_reason or "")
    assert set(outcome.drafts) == {"stack.yaml"}  # what was right is kept for the retry


async def test_a_correction_that_is_still_wrong_is_corrected_once_more(dossier: ProjectDossier) -> None:
    """Seen live: the second version differed from the first and had the same mistake, and nobody asked for a third."""
    first, second = (DOCKERFILE.replace("COPY server.js ./", f"COPY {name} ./") for name in ("app.js", "main.js"))
    model = ScriptedModel(*(_answer(Dockerfile=body) for body in (first, second, DOCKERFILE)), CLEAN)
    outcome, _ = await _run(model, _order(dossier, "Dockerfile"))
    assert outcome.iterations_used == 3 and outcome.status == "accepted"
    assert "'main.js', which does not exist" in model.prompts[2] and outcome.files[0].content == DOCKERFILE


async def test_a_retry_starts_from_what_was_right(dossier: ProjectDossier) -> None:
    model = ScriptedModel(_answer(Dockerfile=DOCKERFILE), CLEAN)
    outcome, _ = await _run(model, _order(dossier, "Dockerfile", "stack.yaml", drafts={"stack.yaml": STACK}))
    assert outcome.status == "accepted" and len(outcome.files) == 2
    assert "<<<FILE stack.yaml>>>" not in model.prompts[0]


async def test_a_rewrite_that_breaks_a_working_file_is_not_kept(dossier: ProjectDossier) -> None:
    review = json.dumps({"findings": [{"path": "Dockerfile", "problem": "Add a cache", "quote": "", "must_fix": True}]})
    worse = DOCKERFILE.replace("COPY server.js ./", "COPY nope.js ./")
    model = ScriptedModel(_answer(Dockerfile=DOCKERFILE), review, _answer(Dockerfile=worse), _answer(Dockerfile=worse))
    outcome, _ = await _run(model, _order(dossier, "Dockerfile"))
    assert outcome.status == "accepted" and outcome.files[0].content == DOCKERFILE
    assert any("Add a cache" in n["message"] for n in outcome.notes)


async def test_a_file_that_was_cut_off_is_asked_for_again(dossier: ProjectDossier) -> None:
    cut = ModelCompletion(
        ok=True, content="<<<FILE Dockerfile>>>\nFROM node:22-slim\nCOPY pack", truncated=True, served_from="provider"
    )
    model = ScriptedModel(cut, _answer(Dockerfile=DOCKERFILE), CLEAN)
    outcome, _ = await _run(model, _order(dossier, "Dockerfile"))
    assert outcome.status == "accepted"
    assert "cut off" in model.prompts[1]


async def test_a_provider_failure_is_reported_as_itself(dossier: ProjectDossier) -> None:
    model = ScriptedModel(ModelCompletion(ok=False, failure_reasons=("g: invalid_credential: bad",)))
    outcome, _ = await _run(model, _order(dossier, "Dockerfile"))
    assert outcome.status == "failed" and "API key" in (outcome.failure_reason or "")
    assert len(model.prompts) == 1


async def test_a_version_that_does_not_exist_is_corrected(dossier: ProjectDossier) -> None:
    class Registry:
        async def corrected(self, files: dict[str, str]) -> dict[str, str]:
            return files

        async def check(self, files: dict[str, str]) -> list[Finding]:
            return [Finding(p, "the image 'node:22-slim' does not exist") for p, b in files.items() if "22-slim" in b]

    fixed = DOCKERFILE.replace("22-slim", "22-alpine")
    model = ScriptedModel(_answer(Dockerfile=DOCKERFILE), _answer(Dockerfile=fixed), CLEAN)
    outcome, _ = await _run(model, _order(dossier, "Dockerfile"), references=Registry())
    assert outcome.files[0].content == fixed
    assert "does not exist" in model.prompts[1]


async def test_a_reviewer_that_cannot_answer_does_not_stop_a_run_that_passed(dossier: ProjectDossier) -> None:
    model = ScriptedModel(
        _answer(Dockerfile=DOCKERFILE), ModelCompletion(ok=False, failure_reasons=("quota_exceeded",))
    )
    outcome, _ = await _run(model, _order(dossier, "Dockerfile"))
    assert outcome.status == "accepted"
    assert outcome.reviewed is False


async def test_a_second_try_at_a_repair_keeps_the_repair(dossier: ProjectDossier) -> None:
    """Seen live: the port was corrected, the file came back for something else, and the next version was made from the one
    in the project, with the old port."""
    broken = DOCKERFILE.replace("COPY server.js ./", "COPY app.js ./")
    model = ScriptedModel(_answer(Dockerfile=broken), _answer(Dockerfile=DOCKERFILE), CLEAN)
    order = _order(dossier, "Dockerfile", situation="# THE FAILURE YOU ARE REPAIRING\n\nPort 7070 is taken.")
    order.files[0].action = "replace"
    await _run(model, order)
    first, second = model.prompts[:2]
    assert "keep everything in them that still applies" in first
    assert "keep everything in them that still applies" not in second, "there is a newer version than the project's"
    assert "Start from that version" in second and "still has to be repaired" in second


async def test_a_repair_does_not_pay_with_what_protects_the_deployment() -> None:
    """Seen live: nginx could not write to its cache as a non-root user, and the correction was to run it as root."""
    assert "USER " in DOCKERFILE
    files = {
        "package.json": PACKAGE,
        "package-lock.json": "{}",
        "server.js": "app.listen(4100)\n",
        "Dockerfile": DOCKERFILE,
    }
    project = build_dossier(name="shop", files=[ProjectFile(p, len(b), p, b) for p, b in files.items()])
    as_root = "\n".join(line for line in DOCKERFILE.splitlines() if not line.startswith("USER ")) + "\n"
    failure = {"situation": "# THE FAILURE YOU ARE REPAIRING\n\nPermission denied."}

    model = ScriptedModel(_answer(Dockerfile=as_root), _answer(Dockerfile=DOCKERFILE), CLEAN)
    outcome, _ = await _run(model, _order(project, "Dockerfile", **failure))
    assert "it no longer has a USER instruction" in model.prompts[1]
    assert outcome.files[0].content == DOCKERFILE

    # The writer may insist. Then the user is told, beside the file.
    model = ScriptedModel(_answer(Dockerfile=as_root), _answer(Dockerfile=as_root), CLEAN)
    outcome, _ = await _run(model, _order(project, "Dockerfile", **failure))
    assert outcome.status == "accepted"
    assert any("it no longer has a USER instruction" in note["message"] for note in outcome.notes)

    # Writing a file for the first time, or anew on the user's word, is not a repair.
    model = ScriptedModel(_answer(Dockerfile=as_root), _answer(Dockerfile=as_root), CLEAN)
    outcome, _ = await _run(model, _order(project, "Dockerfile"))
    assert not any("it no longer has" in note["message"] for note in outcome.notes)


async def test_nobody_waits_for_a_reviewer_who_does_not_come_to_an_end(
    dossier: ProjectDossier, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first live run of an ML project wrote its files in 12 seconds and was then reviewed for three minutes."""

    class Ponders(ScriptedModel):
        async def complete(self, **request: Any) -> ModelCompletion:
            if self.prompts:
                await asyncio.sleep(30)
            return await super().complete(**request)

    monkeypatch.setattr("src.generation.service.REVIEW_SECONDS", 0.05)
    async with asyncio.timeout(5):
        outcome, _ = await _run(Ponders(_answer(Dockerfile=DOCKERFILE)), _order(dossier, "Dockerfile"))
    assert outcome.status == "accepted" and outcome.reviewed is False


async def test_files_that_were_all_accepted_before_cost_no_second_model_call(dossier: ProjectDossier) -> None:
    model = ScriptedModel()
    outcome, _ = await _run(model, _order(dossier, "Dockerfile", drafts={"Dockerfile": DOCKERFILE}))
    assert outcome.status == "accepted" and outcome.files[0].content == DOCKERFILE and model.prompts == []


async def test_an_accepted_file_that_no_longer_fits_the_project_is_written_again(dossier: ProjectDossier) -> None:
    stale = DOCKERFILE.replace("COPY server.js ./", "COPY removed.js ./")
    model = ScriptedModel(_answer(Dockerfile=DOCKERFILE), CLEAN)
    outcome, _ = await _run(model, _order(dossier, "Dockerfile", drafts={"Dockerfile": stale}))
    assert outcome.files[0].content == DOCKERFILE and "removed.js" in model.prompts[0]


async def test_what_was_wrong_before_is_not_forgotten_with_the_next_mistake(dossier: ProjectDossier) -> None:
    """A correction once brought back the mistake of the version before the last, because nobody had told it."""
    first = DOCKERFILE.replace("COPY server.js ./", "COPY missing.js ./")
    second = DOCKERFILE.replace('CMD ["node", "server.js"]', 'CMD ["npm", "run", "nowhere"]')
    model = ScriptedModel(_answer(Dockerfile=first), _answer(Dockerfile=second), _answer(Dockerfile=DOCKERFILE), CLEAN)
    outcome, _ = await _run(model, _order(dossier, "Dockerfile"))
    assert outcome.status == "accepted"
    assert "EARLIER VERSIONS" not in model.prompts[1]
    again = model.prompts[2]
    assert "nowhere" in again and "EARLIER VERSIONS" in again and "missing.js" in again.split("EARLIER VERSIONS")[1]
