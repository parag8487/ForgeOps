# SPDX-License-Identifier: Apache-2.0
"""The engineer consults, proposes and writes the prompt from the project and the decisions, and says when it cannot."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from src.core.model_port import ModelCompletion
from src.core.plan_contract import MAX_BRIEF_CHARS, Answer, Consultation, FileProposal, files_in_brief
from src.core.plan_store import PlanState
from src.core.project_dossier import ProjectDossier, ProjectFile, build_dossier
from src.engineer.routes import PromptRequest
from src.engineer.service import Engineer, EngineerError
from src.engineer.thinking import Abilities

from tests import synthetic_secrets
from tests.support.consultation import as_answered

from .test_engineer_checks import SERVER, _consultation, _proposal
from .test_structured_output import ScriptedModel

READINESS = {
    "score": 41,
    "checks": [
        {"id": "dockerfile_present", "passed": False, "found": "no Dockerfile", "why": "it cannot be packaged"},
        {"id": "readme_present", "passed": True},
    ],
}


@pytest.fixture
def dossier() -> ProjectDossier:
    return build_dossier(name="shop", files=[ProjectFile("server.js", len(SERVER), "h1", SERVER)])


def _plan(**changes: Any) -> PlanState:
    consultation: Consultation = _consultation()
    proposal: FileProposal = _proposal()
    return PlanState(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        readiness=READINESS,
        understanding=consultation.understanding,
        questions=consultation.questions,
        settled=consultation.settled,
        answers={"target": Answer(choice=["b"]), "packaging": Answer(choice=["a"], by="engineer")},
        files=proposal.files,
        delivery=proposal.delivery,
        **changes,
    )


class Watcher:
    def __init__(self) -> None:
        self.thoughts: list[str] = []
        self.notes: list[str] = []

    async def thought(self, text: str) -> None:
        self.thoughts.append(text)

    async def note(self, text: str) -> None:
        self.notes.append(text)


async def test_the_consultation_reads_the_whole_project_the_score_and_what_is_connected(
    dossier: ProjectDossier,
) -> None:
    model, watcher = ScriptedModel(as_answered(_consultation().model_dump(mode="json"))), Watcher()
    result = await Engineer(model).consult(
        dossier=dossier,
        readiness=READINESS,
        abilities=Abilities(agent_connected=True),
        wish="cheap please",
        watcher=watcher,
    )
    prompt = model.prompts[0]
    assert SERVER.strip() in prompt
    assert "41 out of 100" in prompt and "no Dockerfile" in prompt
    assert "The agent is connected now" in prompt and "No GitHub account is connected" in prompt
    assert "cheap please" in prompt
    assert result.value.questions[0].evidence[0].line == 2
    assert watcher.thoughts == ["looking at the port"]


async def test_an_unusable_consultation_is_corrected_and_not_shown(dossier: ProjectDossier) -> None:
    incomplete = _consultation()
    incomplete.settled = []
    model = ScriptedModel(
        as_answered(incomplete.model_dump(mode="json")), as_answered(_consultation().model_dump(mode="json"))
    )
    result = await Engineer(model).consult(
        dossier=dossier, readiness=READINESS, abilities=Abilities(), watcher=Watcher()
    )
    assert result.value.settled
    assert "neither asked about nor settled" in model.prompts[1]


async def test_the_file_proposal_is_made_from_the_answers(dossier: ProjectDossier) -> None:
    accounts = [{"decision": one, "files": ["deploy/api.Dockerfile"]} for one in ("target", "packaging")]
    # They chose AWS. A plan that only goes to this computer says so, or it is asked for again.
    here = [{"what": "AWS", "because": "The account is not open yet."}]
    forgetful = _proposal(decisions=accounts[:1])
    model = ScriptedModel(forgetful.model_dump_json(), _proposal(decisions=accounts, left_out=here).model_dump_json())
    result = await Engineer(model).propose(dossier=dossier, plan=_plan(), abilities=Abilities(), watcher=Watcher())
    prompt = model.prompts[0]
    assert "- [target] What about target?" in prompt and "The user chose: On AWS Fargate" in prompt
    assert "what becomes of the decision 'packaging' (On your own computer)" in model.prompts[1]
    assert "the user wants it on AWS as well, and no step goes there" in model.prompts[1]
    assert "The user left this to you, and you chose: On your own computer" in prompt
    assert [f.path for f in result.value.files] == ["deploy/api.Dockerfile"]
    assert result.value.files[0].fixes == ["dockerfile_present"]


BRIEF = "## Goal\nRun it.\n\n## Files\n\n### deploy/api.Dockerfile\nUse Node 22.\n\n## Rules\nNo extras.\n"


async def test_the_prompt_is_written_for_exactly_the_approved_files(dossier: ProjectDossier) -> None:
    plan = _plan()
    plan.files[0].details[0].on = False
    model = ScriptedModel(BRIEF)
    result = await Engineer(model).write_brief(dossier=dossier, plan=plan, abilities=Abilities(), watcher=Watcher())
    assert set(files_in_brief(result.value)) == {"deploy/api.Dockerfile"}
    assert "NOT WANTED, leave it out: Run as a non-root user" in model.prompts[0]
    assert model.options[0].get("json_output") in (None, False)


async def test_a_prompt_that_adds_or_forgets_a_file_is_written_again(dossier: ProjectDossier) -> None:
    wrong = BRIEF.replace("### deploy/api.Dockerfile", "### deploy/api.Dockerfile\nx\n\n### k8s/extra.yaml")
    model = ScriptedModel("## Goal\nno files at all\n", wrong, BRIEF)
    result = await Engineer(model).write_brief(dossier=dossier, plan=_plan(), abilities=Abilities(), watcher=Watcher())
    assert set(files_in_brief(result.value)) == {"deploy/api.Dockerfile"}
    assert "deploy/api.Dockerfile" in model.prompts[1]
    assert "k8s/extra.yaml" in model.prompts[2]


async def test_a_prompt_too_long_to_be_edited_is_written_again(dossier: ProjectDossier) -> None:
    """The user may save back whatever the engineer wrote, so what does not fit the editor is not accepted."""
    model = ScriptedModel(BRIEF + "x" * MAX_BRIEF_CHARS, BRIEF)
    result = await Engineer(model).write_brief(dossier=dossier, plan=_plan(), abilities=Abilities(), watcher=Watcher())
    assert result.value.strip() == BRIEF.strip() and "write it shorter" in model.prompts[1]
    PromptRequest(text="## Files\n" + "x" * (MAX_BRIEF_CHARS - 10))


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("gemini: invalid_credential: HTTP 400 API key not valid", "key"),
        ("gemini: quota_exceeded: HTTP 429", "limit of your ai key"),
        ("gemini: model_unavailable: HTTP 404", "model"),
        ("something odd", "something odd"),
    ],
)
async def test_a_failure_is_said_in_words_that_name_the_remedy(dossier: ProjectDossier, reason: str, said: str) -> None:
    async def no_wait(_seconds: float) -> None:
        return None

    model = ScriptedModel(*[ModelCompletion(ok=False, failure_reasons=(reason,))] * 2)
    with pytest.raises(EngineerError) as failure:
        await Engineer(model, sleep=no_wait).consult(
            dossier=dossier, readiness=READINESS, abilities=Abilities(), watcher=Watcher()
        )
    assert said in str(failure.value).lower()


async def test_a_secret_in_a_project_file_is_not_sent(dossier: ProjectDossier) -> None:
    key = synthetic_secrets.google_key()
    leaky = build_dossier(name="shop", files=[ProjectFile("a.py", 10, "h", f"KEY='{key}'")])
    model = ScriptedModel(as_answered(_consultation().model_dump(mode="json")))
    await Engineer(model).consult(dossier=leaky, readiness=READINESS, abilities=Abilities(), watcher=Watcher())
    assert key not in model.prompts[0]
