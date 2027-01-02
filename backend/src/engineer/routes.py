# SPDX-License-Identifier: Apache-2.0
"""The engineer's HTTP surface: one plan, made step by step, for manual and automatic mode alike.

    POST /projects/{id}/plans     needs a readiness score
    POST /plans/{id}/consult      the engineer reads the project and asks
    PUT  /plans/{id}/answers      the user decides, or lets the engineer decide
    POST /plans/{id}/files        the engineer chooses the files that needs
    PUT  /plans/{id}/files        the user keeps, drops and switches
    POST /plans/{id}/prompt       the engineer writes the prompt
    PUT  /plans/{id}/prompt       the user edits it
    POST /generation/runs         writes exactly the files the prompt names (see `generation/routes.py`)
    POST /projects/{id}/fix       a failed deployment is diagnosed from its exact error
    POST /projects/{id}/improve   one that works is changed, or looked at for what could be better
    PUT  /plans/{id}/ideas        the user chooses among what was found

    POST /engineer/observe        a remark on what the user just did, when it deserves one
    POST /engineer/ask            an answer about this project

Each step needs the one before it, and changing an earlier step clears the later ones, because they were decided from it.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal
from ..auth.principal import Principal
from ..core.agent_presence import connected_sql
from ..core.db import apply_tenant_context, get_session
from ..core.errors import ProblemException, problem
from ..core.feasibility import check_plan
from ..core.incident_port import ConclusionRecorder, EvidenceRecord, MetricsEvidencePort
from ..core.lessons import NOTHING, LessonPort
from ..core.memory_port import MemoryPort
from ..core.model_choice import choose_model, everyday_model, question_model
from ..core.model_port import plain_reason
from ..core.plan_contract import (
    MAX_BRIEF_CHARS,
    Answer,
    PlannedFile,
    files_in_brief,
    included_files,
    missing_files,
    path_problem,
)
from ..core.plan_store import PlanState, create_plan, is_for_this_code, list_plans, load_plan, update_plan
from ..core.project_dossier import ProjectDossier, load_project_dossier, project_fingerprint
from ..core.project_source import project_source
from ..core.readiness_snapshot import readiness_snapshot
from ..core.repository_names import comes_from_github, repositories_said, speaks_of_github
from ..core.rule_port import RulesUnavailableError
from ..core.running_port import RunningPort
from ..core.sse import SSEEventType
from ..core.structured_output import complete_when_available
from ..core.tenancy import load_visible_project, tenant_clause, tenant_params
from .acting import AsItIsWritten, question_of, visible_part, wants_something
from .aws import accounts_text, closed_services
from .checks import answer_problems, decided_anew, fill_recommended, to_carry_out
from .diagnosis import (
    Diagnosis,
    Failure,
    as_conclusion,
    known_cause,
    lesson_to_keep,
    load_automatic_failure,
    load_deployment_failure,
    load_incident_failure,
)
from .improving import changes_of
from .job_routes import job_of_answer, their_repositories, with_real_repositories
from .jobs import job_lines
from .looking_up import ErrorLookup, as_told_by_others
from .right_now import right_now
from .ruling import RuleFacts, write_rule
from .runner import Stream, run_and_stream
from .service import Engineer, EngineerError, Outcome
from .thinking import Abilities
from .watching import (
    Did,
    Memory,
    answer_instruction,
    digest_of,
    look_around,
    pages_for,
    remark_on,
    says_it_again,
)

logger = logging.getLogger(__name__)

#: Said when an answer wanted something done and no job came of it.
NOT_BEGUN: Final = (
    "I could not turn that into steps, so nothing has begun. Say it once more, in this order: which project, where it "
    "goes, and the folder if it matters."
)

router = APIRouter(prefix="/api/v1", tags=["engineer"], dependencies=[Depends(require_principal)])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
PrincipalDep = Annotated[Principal, Depends(require_principal)]


class PlanRequest(BaseModel):
    mode: Literal["manual", "automatic"] = "manual"
    #: The model to use for the whole plan, or None for the installation's default.
    endpoint_id: str | None = Field(default=None, max_length=100)
    wish: str = Field(default="", max_length=4000)
    #: False makes the plan as if nothing had been learned yet, to compare the two.
    lessons: bool = True


class AnswersRequest(BaseModel):
    answers: dict[str, Answer] = Field(default_factory=dict, max_length=40)
    #: Take the engineer's recommendation for everything the user left open.
    decide_for_me: bool = False


class FileChoice(BaseModel):
    path: str = Field(max_length=400)
    include: bool = True
    details: dict[str, bool] = Field(default_factory=dict, max_length=32)
    note: str = Field(default="", max_length=1000)


class AddedFile(BaseModel):
    path: str = Field(min_length=1, max_length=400)
    purpose: str = Field(min_length=3, max_length=500)


class FilesRequest(BaseModel):
    files: list[FileChoice] = Field(default_factory=list, max_length=64)
    add: list[AddedFile] = Field(default_factory=list, max_length=16)


class PromptRequest(BaseModel):
    text: str = Field(min_length=20, max_length=MAX_BRIEF_CHARS)


def present(plan: PlanState, *, stale: bool = False) -> dict[str, Any]:
    """The plan as the page reads it. File bodies stay on the server; the page only needs to know which were kept."""
    document = plan.model_dump(mode="json", exclude={"drafts", "tenant_id", "created_by", "at_work"})
    if plan.working and not plan.at_work:
        document |= {"working": None, "problem": "The engineer was interrupted, because ForgeOps restarted. Ask again."}
    document["written"] = sorted(plan.drafts)
    for shown, step in zip(document["delivery"], plan.delivery, strict=True):
        shown["missing"] = missing_files(step, plan.files)
    document["stale"] = stale
    document["warnings"] = _warnings(plan)
    return document


def _warnings(plan: PlanState) -> list[str]:
    warnings = [
        f"{f.path} is off, but the deployment cannot work without it." for f in plan.files if f.needed and not f.include
    ]
    for step in plan.delivery:
        if missing := missing_files(step, plan.files):
            warnings.append(f"'{step.title}' uses {', '.join(missing)}, which is off, so that step cannot run.")
    return warnings


async def _visible_plan(session: AsyncSession, principal: Principal, plan_id: uuid.UUID) -> PlanState:
    """The plan, or the same non-disclosing 403 whether it is absent or belongs to another tenant."""
    plan = await load_plan(session, plan_id=plan_id)
    await load_visible_project(
        session, project_id=plan.project_id if plan is not None else uuid.UUID(int=0), tenant_id=principal.tenant_id
    )
    assert plan is not None  # an absent plan names a project nobody can see
    return plan


def _needs(plan: PlanState, stage: str, sentence: str) -> None:
    if not plan.reached(stage):
        raise problem("plan-not-ready", detail=sentence)


def _not_working(plan: PlanState) -> None:
    if plan.at_work:
        raise problem(
            "plan-not-ready", detail="The engineer is working on this plan. Wait for that to finish before changing it."
        )


def _invalid(problems: list[str]) -> ProblemException:
    return problem("plan-invalid", detail=" ".join(problems), errors=[{"message": p} for p in problems])


async def load_abilities(
    session: AsyncSession, *, project_id: uuid.UUID, principal: Principal, memory: MemoryPort | None, accounts: Any
) -> Abilities:
    """What is connected right now, and what this project's owner asked to be remembered. No credential is opened."""
    there = (
        await session.execute(
            text(f"SELECT 1 FROM agent_devices WHERE project_id = :p AND {connected_sql()} LIMIT 1"),  # noqa: S608
            {"p": project_id},
        )
    ).first()
    user = principal.user_id if principal.kind == "user" else None
    github = (
        await session.execute(text("SELECT 1 FROM github_account_links WHERE user_id = :u LIMIT 1"), {"u": user})
    ).first()
    vercel = (
        await session.execute(text("SELECT 1 FROM provider_credentials WHERE key_ref = :r"), {"r": f"vercel:{user}"})
    ).first()
    cloudflare = (
        await session.execute(
            text("SELECT 1 FROM provider_credentials WHERE key_ref = :r"), {"r": f"cloudflare:{user}"}
        )
    ).first()
    names = (
        await session.execute(
            text("SELECT name FROM environments WHERE project_id = :p ORDER BY name"), {"p": project_id}
        )
    ).scalars()
    remembered = await memory.memory_for_prompt(session, project_id=project_id) if memory is not None else None
    connected = [one for one in await accounts.visible(session, principal=principal) if one.account]
    places = await session.execute(
        text(
            "SELECT e.name, a.name AS account, coalesce(e.cloud_region, a.region) AS region FROM environments e "
            "JOIN cloud_accounts a ON a.id = e.cloud_account_id WHERE e.project_id = :p ORDER BY e.position"
        ),
        {"p": project_id},
    )
    return Abilities(
        aws=accounts_text(connected, {str(row.name): (str(row.account), str(row.region)) for row in places}),
        aws_closed=closed_services(connected),
        remembered=remembered.content if remembered is not None else "",
        agent_connected=there is not None,
        github_connected=github is not None,
        vercel_connected=vercel is not None,
        cloudflare_connected=cloudflare is not None,
        environments=tuple(str(name) for name in names),
    )


def _memory(request: Request) -> MemoryPort | None:
    return getattr(request.app.state, "memory_port", None)


async def _earlier_plan(request: Request, plan: PlanState) -> PlanState | None:
    """The last plan of this project in which somebody decided something."""
    async with request.app.state.sessionmaker() as session:
        await apply_tenant_context(session)
        plans = await list_plans(session, project_id=plan.project_id, limit=10)
    return next((p for p in plans if p.id != plan.id and p.answers), None)


async def _not_read(session: AsyncSession, project_id: uuid.UUID) -> ProblemException:
    """Why there is nothing to plan from. What to do differs: start the agent, wait, or get the files from GitHub."""
    source = await project_source(session, project_id)
    return problem("plan-not-ready", detail=source.for_people() if source else "There is no such project.")


async def _read_project(
    request: Request, plan: PlanState, principal: Principal, stream: Stream
) -> tuple[ProjectDossier, Abilities]:
    """The whole project, read in a session that is closed again before the model is asked anything."""
    await stream.note("Reading the whole project")
    async with request.app.state.sessionmaker() as session:
        await apply_tenant_context(session)
        dossier = await load_project_dossier(session, project_id=plan.project_id)
        if dossier is None:
            raise await _not_read(session, plan.project_id)
        abilities = await load_abilities(
            session,
            project_id=plan.project_id,
            principal=principal,
            memory=_memory(request),
            accounts=request.app.state.cloud_accounts,
        )
        lessons: LessonPort | None = getattr(request.app.state, "lessons", None)
        taught = await lessons.for_plan(session, plan=plan, dossier=dossier) if lessons else NOTHING
        abilities = replace(abilities, taught=taught.text)
    await stream.note(
        f"Read {len(dossier.files)} files and found {len(dossier.facts)} facts that matter for a deployment"
    )
    if count := len(taught.lessons):
        await stream.note(f"Keeping in mind {count} {'thing' if count == 1 else 'things'} earlier deployments taught")
    return dossier, abilities


def _total(plan: PlanState, usage: dict[str, int]) -> dict[str, int]:
    return {name: plan.usage.get(name, 0) + usage.get(name, 0) for name in {*plan.usage, *usage}}


# ─── the plan ─────────────────────────────────────────────────────────────────


@router.post(
    "/projects/{project_id}/plans", status_code=201, summary="Start a deployment plan from the readiness score"
)
async def start_plan(
    project_id: uuid.UUID, body: PlanRequest, request: Request, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    project = await load_visible_project(session, project_id=project_id, tenant_id=principal.tenant_id)
    # Before anything is stored, so an unusable model is a message beside the selector and not a dead plan.
    choose_model(request.app.state, body.endpoint_id)
    readiness = await readiness_snapshot(session, project_id=project_id, settings=project.get("settings"))
    fingerprint = await project_fingerprint(session, project_id=project_id)
    if readiness is None or fingerprint is None:
        raise await _not_read(session, project_id)
    plan = await create_plan(
        session,
        PlanState(
            id=uuid.uuid4(),
            project_id=project_id,
            tenant_id=principal.tenant_id,
            created_by=principal.user_id if principal.kind == "user" else None,
            mode=body.mode,
            endpoint_id=body.endpoint_id,
            fingerprint=fingerprint,
            wish=body.wish,
            lessons=body.lessons,
            readiness=readiness,
        ),
    )
    return present(plan)


@router.get("/projects/{project_id}/plans", summary="This project's plans, newest first")
async def read_plans(
    project_id: uuid.UUID, principal: PrincipalDep, session: SessionDep, limit: int = 10
) -> dict[str, Any]:
    await load_visible_project(session, project_id=project_id, tenant_id=principal.tenant_id)
    plans = await list_plans(session, project_id=project_id, limit=limit)
    return {"plans": [present(plan, stale=not await is_for_this_code(session, plan)) for plan in plans]}


@router.get("/plans/{plan_id}", summary="One plan")
async def read_plan(plan_id: uuid.UUID, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    plan = await _visible_plan(session, principal, plan_id)
    return present(plan, stale=not await is_for_this_code(session, plan))


@router.get("/plans/{plan_id}/check", summary="What would stop this plan, before anything is started")
async def check(
    plan_id: uuid.UUID, principal: PrincipalDep, session: SessionDep, environment_id: uuid.UUID | None = None
) -> dict[str, Any]:
    plan = await _visible_plan(session, principal, plan_id)
    verdict = await check_plan(session, plan=plan, environment_id=environment_id, user_id=principal.user_id)
    return {"obstacles": [one.as_json() for one in verdict.obstacles]}


# ─── asking ───────────────────────────────────────────────────────────────────

_AFTER_ANSWERS: dict[str, Any] = {
    "files": [],
    "delivery": [],
    "left_out": [],
    "brief": None,
    "brief_edited": False,
    "drafts": {},
}


@router.post(
    "/plans/{plan_id}/consult",
    summary="The engineer reads the project and asks what has to be decided",
    response_class=StreamingResponse,
)
async def consult(
    plan_id: uuid.UUID, request: Request, principal: PrincipalDep, session: SessionDep
) -> StreamingResponse:
    plan = await _visible_plan(session, principal, plan_id)
    engineer = Engineer(choose_model(request.app.state, plan.endpoint_id))

    async def job(plan: PlanState, stream: Stream) -> dict[str, Any]:
        dossier, abilities = await _read_project(request, plan, principal, stream)
        await stream.note(
            f"Going through the readiness findings ({plan.readiness.get('score')} out of 100) and what this project needs to run"
        )
        outcome = await engineer.consult(
            dossier=dossier,
            readiness=plan.readiness,
            abilities=abilities,
            watcher=stream,
            wish=plan.wish,
            earlier=await _earlier_plan(request, plan),
        )
        return {
            "understanding": outcome.value.understanding,
            "questions": outcome.value.questions,
            "settled": outcome.value.settled,
            "answers": {},
            "fingerprint": dossier.fingerprint,
            "usage": _total(plan, outcome.usage),
            "stage": "consulted",
            **_AFTER_ANSWERS,
        }

    return await run_and_stream(request, session, plan=plan, label="consulting", job=job, present=present)


@router.put("/plans/{plan_id}/answers", summary="Decide, or let the engineer decide")
async def answer(
    plan_id: uuid.UUID, body: AnswersRequest, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    plan = await _visible_plan(session, principal, plan_id)
    _needs(plan, "consulted", "The engineer has not asked anything yet.")
    _not_working(plan)
    known = {q.id for q in plan.questions}
    # An answer the page sends is the user's, unless it repeats a decision that was left to the engineer.
    answers = {k: v for k, v in body.answers.items() if k in known and v.given}
    if body.decide_for_me:
        answers = fill_recommended(plan.questions, answers)
    if problems := answer_problems(plan.questions, answers):
        raise _invalid(problems)
    await update_plan(session, plan_id=plan.id, answers=answers, stage="answered", problem=None, **_AFTER_ANSWERS)
    updated = await load_plan(session, plan_id=plan.id)
    assert updated is not None
    return present(updated)


# ─── files ────────────────────────────────────────────────────────────────────


@router.post(
    "/plans/{plan_id}/files",
    summary="The engineer chooses the files the decisions need",
    response_class=StreamingResponse,
)
async def propose_files(
    plan_id: uuid.UUID, request: Request, principal: PrincipalDep, session: SessionDep
) -> StreamingResponse:
    plan = await _visible_plan(session, principal, plan_id)
    _needs(plan, "answered", "Answer the engineer's questions first; the files follow from the answers.")
    engineer = Engineer(choose_model(request.app.state, plan.endpoint_id))

    async def job(plan: PlanState, stream: Stream) -> dict[str, Any]:
        dossier, abilities = await _read_project(request, plan, principal, stream)
        await stream.note("Working out which files your decisions need, and nothing beyond them")
        outcome = await engineer.propose(dossier=dossier, plan=plan, abilities=abilities, watcher=stream)
        if outcome.value.impossible:
            raise EngineerError(
                "What you chose cannot work together, so I have planned nothing yet. "
                + " ".join(f"{one.what.rstrip('. ')}. {one.instead.rstrip('. ')}." for one in outcome.value.impossible)
            )
        return {
            **_AFTER_ANSWERS,
            "answers": plan.answers | decided_anew(outcome.value, to_carry_out(plan.questions, plan.answers)),
            "files": outcome.value.files,
            "delivery": outcome.value.delivery,
            "left_out": outcome.value.left_out,
            "usage": _total(plan, outcome.usage),
            "stage": "proposed",
        }

    return await run_and_stream(request, session, plan=plan, label="choosing_files", job=job, present=present)


@router.put("/plans/{plan_id}/files", summary="Keep, drop and adjust the files")
async def choose_files(
    plan_id: uuid.UUID, body: FilesRequest, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    plan = await _visible_plan(session, principal, plan_id)
    _needs(plan, "proposed", "The engineer has not proposed any files yet.")
    _not_working(plan)
    choices = {c.path: c for c in body.files}
    files: list[PlannedFile] = []
    for file in plan.files:
        choice = choices.get(file.path)
        if choice is not None:
            file.include, file.note = choice.include, choice.note
            for detail in file.details:
                detail.on = choice.details.get(detail.id, detail.wanted)
        files.append(file)
    problems = []
    listed = {f.path.lower() for f in files}
    for added in body.add:
        path = added.path.replace("\\", "/").removeprefix("./")
        if (reason := path_problem(path)) is not None:
            problems.append(f"'{added.path}' cannot be written: {reason}.")
        elif path.lower() in listed:
            problems.append(f"'{path}' is already in the list.")
        else:
            listed.add(path.lower())
            files.append(await _users_file(session, plan, path, added.purpose))
    if problems:
        raise _invalid(problems)
    await update_plan(
        session, plan_id=plan.id, files=files, stage="chosen", brief=None, brief_edited=False, drafts={}, problem=None
    )
    updated = await load_plan(session, plan_id=plan.id)
    assert updated is not None
    return present(updated)


async def _users_file(session: AsyncSession, plan: PlanState, path: str, purpose: str) -> PlannedFile:
    exists = (
        await session.execute(
            text("SELECT 1 FROM file_tree WHERE project_id = :p AND path = :f"), {"p": plan.project_id, "f": path}
        )
    ).first()
    return PlannedFile(
        path=path,
        action="replace" if exists else "create",
        purpose=purpose[:500],
        because="You asked for it.",
        include=True,
    )


# ─── the prompt ───────────────────────────────────────────────────────────────


@router.post(
    "/plans/{plan_id}/prompt",
    summary="Write the prompt from the score, the project and the choices",
    response_class=StreamingResponse,
)
async def write_prompt(
    plan_id: uuid.UUID, request: Request, principal: PrincipalDep, session: SessionDep
) -> StreamingResponse:
    plan = await _visible_plan(session, principal, plan_id)
    _needs(plan, "chosen", "Choose the files first; the prompt is written for exactly those.")
    if not included_files(plan.files):
        raise problem("plan-not-ready", detail="Every file is off, so there is nothing to write a prompt for.")
    engineer = Engineer(choose_model(request.app.state, plan.endpoint_id))

    async def job(plan: PlanState, stream: Stream) -> dict[str, Any]:
        dossier, abilities = await _read_project(request, plan, principal, stream)
        await stream.note(f"Writing the prompt for {len(included_files(plan.files))} file(s)")
        outcome = await engineer.write_brief(dossier=dossier, plan=plan, abilities=abilities, watcher=stream)
        return {
            "brief": outcome.value,
            "brief_edited": False,
            "drafts": {},
            "usage": _total(plan, outcome.usage),
            "stage": "briefed",
        }

    return await run_and_stream(request, session, plan=plan, label="writing_prompt", job=job, present=present)


@router.put("/plans/{plan_id}/prompt", summary="Edit the prompt; the files it names are the files that are written")
async def edit_prompt(
    plan_id: uuid.UUID, body: PromptRequest, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    plan = await _visible_plan(session, principal, plan_id)
    _needs(plan, "briefed", "There is no prompt to edit yet.")
    _not_working(plan)
    named = files_in_brief(body.text)
    problems = [
        f"'{path}' cannot be written: {reason}." for path in named if (reason := path_problem(path)) is not None
    ]
    if not named:
        problems.append(
            "The prompt names no files. Keep a '## Files' section with one '### path' heading for each file."
        )
    if problems:
        raise _invalid(problems)
    known = {f.path for f in plan.files}
    for file in plan.files:
        file.include = file.path in named
    for path, about in named.items():
        if path not in known:
            plan.files += [await _users_file(session, plan, path, about or "Described in the prompt.")]
    await update_plan(
        session,
        plan_id=plan.id,
        brief=body.text,
        brief_edited=True,
        files=plan.files,
        drafts={},
        stage="briefed",
        problem=None,
    )
    updated = await load_plan(session, plan_id=plan.id)
    assert updated is not None
    return present(updated)


class ValuesRequest(BaseModel):
    """What the user knows better: it starts without these."""

    not_needed: list[str] = Field(min_length=1, max_length=40)


@router.put("/plans/{plan_id}/values", summary="Say that it starts without some of the values the plan asks for")
async def edit_values(
    plan_id: uuid.UUID, body: ValuesRequest, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    plan = await _visible_plan(session, principal, plan_id)
    _not_working(plan)
    for step in plan.delivery:
        step.settings.environment = [name for name in step.settings.environment if name not in body.not_needed]
    await update_plan(session, plan_id=plan.id, delivery=plan.delivery)
    updated = await load_plan(session, plan_id=plan.id)
    assert updated is not None
    return present(updated)


# ─── when it fails ────────────────────────────────────────────────────────────


class FixRequest(BaseModel):
    """Which failure to look at. The error itself is read here, on the server, whole.

    An automatic run names itself and the delivery that failed in it. The delivery has the most exact account.
    """

    deployment_id: uuid.UUID | None = None
    autonomous_run_id: uuid.UUID | None = None
    incident_id: uuid.UUID | None = None
    #: Used only when the failed deployment had no plan of its own.
    endpoint_id: str | None = Field(default=None, max_length=100)


_REPAIR_BRIEF = """## Goal
Get this project's existing deployment working. Keep everything in it that works.

## Files
"""


@router.post(
    "/projects/{project_id}/fix",
    summary="Diagnose a failed deployment from its exact error",
    response_class=StreamingResponse,
)
async def fix(
    project_id: uuid.UUID, body: FixRequest, request: Request, principal: PrincipalDep, session: SessionDep
) -> StreamingResponse:
    project = await load_visible_project(session, project_id=project_id, tenant_id=principal.tenant_id)
    found = None
    if body.deployment_id is not None:
        found = await load_deployment_failure(session, deployment_id=body.deployment_id, project_id=project_id)
    elif body.autonomous_run_id is not None:
        found = await load_automatic_failure(session, run_id=body.autonomous_run_id, project_id=project_id)
    elif body.incident_id is not None:
        found = await load_incident_failure(session, incident_id=body.incident_id, project_id=project_id)
    if found is None:
        raise problem("plan-not-ready", detail="That deployment did not fail, so there is no error to look at.")
    failure, plan_id = found
    failure.source.update({k: str(v) for k, v in body.model_dump(exclude={"endpoint_id"}).items() if v is not None})
    plan = await load_plan(session, plan_id=plan_id) if plan_id is not None else None
    if plan is None or plan.project_id != project_id:
        plan = await _repair_plan(session, project, principal, body.endpoint_id)
    engineer = Engineer(choose_model(request.app.state, plan.endpoint_id))
    return await run_and_stream(
        request,
        session,
        plan=plan,
        label="diagnosing",
        job=_diagnosis_job(request, principal, engineer, failure),
        present=present,
    )


async def _repair_plan(
    session: AsyncSession, project: dict[str, Any], principal: Principal, endpoint_id: str | None
) -> PlanState:
    """A plan for a deployment that was made without one, so its repair goes the same way as every other."""
    project_id = project["id"]
    readiness = await readiness_snapshot(session, project_id=project_id, settings=project.get("settings"))
    fingerprint = await project_fingerprint(session, project_id=project_id)
    if readiness is None or fingerprint is None:
        raise await _not_read(session, project_id)
    plan = await create_plan(
        session,
        PlanState(
            id=uuid.uuid4(),
            project_id=project_id,
            tenant_id=principal.tenant_id,
            created_by=principal.user_id if principal.kind == "user" else None,
            endpoint_id=endpoint_id,
            fingerprint=fingerprint,
            readiness=readiness,
        ),
    )
    await update_plan(session, plan_id=plan.id, brief=_REPAIR_BRIEF, stage="briefed")
    stored = await load_plan(session, plan_id=plan.id)
    assert stored is not None
    return stored


async def _measured(request: Request, plan: PlanState, stream: Stream) -> list[EvidenceRecord]:
    port: MetricsEvidencePort | None = getattr(request.app.state, "metrics_evidence", None)
    if port is None:
        return []
    await stream.note("Looking at what was measured around it")
    return await port.incident_evidence(tenant_id=plan.tenant_id)


async def _keep_with_the_incident(
    request: Request, plan: PlanState, failure: Failure, outcome: Outcome[Diagnosis], evidence: list[EvidenceRecord]
) -> None:
    recorder: ConclusionRecorder | None = getattr(request.app.state, "incident_conclusions", None)
    if recorder is None:
        return
    async with request.app.state.sessionmaker() as session:
        await apply_tenant_context(session)
        await recorder.record_conclusion(
            session,
            project_id=plan.project_id,
            source=failure.source,
            conclusion=as_conclusion(outcome.value, failure),
            evidence=evidence,
            model=outcome.endpoint_id or "",
        )
        await session.commit()


async def _failed_step(request: Request, failure: Failure) -> str | None:
    """Which step of the plan it was, so that only the same step can show that the repair worked."""
    if (deployment_id := failure.source.get("deployment_id")) is None:
        return None
    async with request.app.state.sessionmaker() as session:
        await apply_tenant_context(session)
        return await session.scalar(
            text("SELECT delivery->>'title' FROM deployments WHERE id = :id"), {"id": uuid.UUID(deployment_id)}
        )


async def _what_others_wrote(request: Request, failure: Failure, dossier: ProjectDossier, stream: Stream) -> str:
    """What is known about this error elsewhere. Asked before thinking, because a model that has not seen an error guesses."""
    lookup: ErrorLookup | None = getattr(request.app.state, "error_lookup", None)
    if lookup is None or known_cause(failure) is not None:
        return ""
    owner = (dossier.repo_url or "").rstrip("/").split("/")[-2:]
    found = await lookup.others_about(failure.text, private=[dossier.name, *owner])
    if found:
        await stream.note("Others have had this error. Reading what solved it for them")
    return found


def _diagnosis_job(request: Request, principal: Principal, engineer: Engineer, reported: Failure) -> Any:
    async def job(plan: PlanState, stream: Stream) -> dict[str, Any]:
        failure = reported
        await stream.note(f"Reading the exact error from the {failure.phase}")
        evidence = []
        if "deployment_id" in failure.source:
            evidence += [EvidenceRecord("deployment", True, f"What the agent reported from the {failure.phase}.")]
        if "incident_id" in failure.source:
            measured = await _measured(request, plan, stream)
            evidence += measured
            said = "\n".join(f"{'Measured' if m.reachable else 'Not known'}: {m.summary}" for m in measured)
            failure = replace(failure, text=f"{failure.text}\n\n{said}".strip())
        dossier, abilities = await _read_project(request, plan, principal, stream)
        evidence += [EvidenceRecord("project", True, f"The project itself, {len(dossier.files)} files.")]
        others = await _what_others_wrote(request, failure, dossier, stream)
        outcome = await engineer.diagnose(
            dossier=dossier,
            plan=plan,
            failure=failure,
            abilities=abilities,
            watcher=stream,
            others=as_told_by_others(others),
        )
        await _keep_with_the_incident(request, plan, failure, outcome, evidence)
        value = outcome.value
        known = {f.path: f for f in plan.files}
        for change in value.changes:
            if change.path in known:
                known[change.path].include = True
                known[change.path].action = "replace" if change.path in dossier.paths else "create"
            else:
                plan.files += [
                    PlannedFile(
                        path=change.path,
                        action="replace" if change.path in dossier.paths else "create",
                        kind="deployment"
                        if change.path in dossier.deployment_files or change.path not in dossier.paths
                        else "application",
                        purpose=change.why[:500],
                        because=value.cause[:700],
                        needed=True,
                    )
                ]
        entry = {
            **value.model_dump(mode="json", exclude={"lesson"}),
            **lesson_to_keep(
                value, dossier=dossier, to_aws=any(step.settings.cloud == "aws" for step in plan.delivery)
            ),
            "step": await _failed_step(request, failure),
            "phase": failure.phase,
            "failure": failure.text,
            "others": others,
            "source": failure.source,
            "at": datetime.now(UTC).isoformat(),
        }
        return {"history": [*plan.history, entry], "files": plan.files, "usage": _total(plan, outcome.usage)}

    return job


# ─── changing what runs ───────────────────────────────────────────────────────


class ImproveRequest(BaseModel):
    deployment_id: uuid.UUID
    #: What should be different, in the user's words. Without any, the engineer looks for what it would do.
    wish: str = Field(default="", max_length=2000)
    #: Also read what it really cost. AWS charges a cent for that.
    bill: bool = False
    #: Used only when the deployment had no plan of its own.
    endpoint_id: str | None = Field(default=None, max_length=100)


class ChosenIdeas(BaseModel):
    ideas: list[str] = Field(min_length=1, max_length=8)


@router.post(
    "/projects/{project_id}/improve",
    summary="Say what should be different about a deployment, or ask what the engineer would do about it",
    response_class=StreamingResponse,
)
async def improve(
    project_id: uuid.UUID, body: ImproveRequest, request: Request, principal: PrincipalDep, session: SessionDep
) -> StreamingResponse:
    """The ideas are kept with the plan. Nothing is changed before the user has chosen some of them."""
    project = await load_visible_project(session, project_id=project_id, tenant_id=principal.tenant_id)
    port: RunningPort = request.app.state.running_deployments
    running = await port.facts(
        session, principal=principal, project_id=project_id, deployment_id=body.deployment_id, bill=body.bill
    )
    plan = await load_plan(session, plan_id=running.plan_id) if running.plan_id is not None else None
    if plan is None or plan.project_id != project_id:
        plan = await _repair_plan(session, project, principal, body.endpoint_id)
    engineer = Engineer(choose_model(request.app.state, plan.endpoint_id))

    async def job(plan: PlanState, stream: Stream) -> dict[str, Any]:
        await stream.note(f"Looking at how '{running.title}' is doing in {running.environment}")
        if running.unseen:
            await stream.note(f"It could not be looked at just now: {running.unseen}")
        dossier, abilities = await _read_project(request, plan, principal, stream)
        outcome = await engineer.improve(
            dossier=dossier, plan=plan, running=running, wish=body.wish, abilities=abilities, watcher=stream
        )
        entry = {
            "kind": "improvement",
            "wish": body.wish.strip(),
            **outcome.value.model_dump(mode="json"),
            "chosen": [],
            "changes": [],
            "source": {"deployment_id": str(body.deployment_id)},
            "at": datetime.now(UTC).isoformat(),
        }
        return {"history": [*plan.history, entry], "usage": _total(plan, outcome.usage)}

    return await run_and_stream(request, session, plan=plan, label="improving", job=job, present=present)


@router.put("/plans/{plan_id}/ideas", summary="Choose which of the engineer's ideas are carried out")
async def choose_ideas(
    plan_id: uuid.UUID, body: ChosenIdeas, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    """The files they concern are written with `POST /generation/runs` and `repair`, like any other correction."""
    plan = await _visible_plan(session, principal, plan_id)
    _not_working(plan)
    last = plan.history[-1] if plan.history else {}
    if last.get("kind") != "improvement":
        raise problem("plan-not-ready", detail="There are no ideas to choose from. Ask the engineer first.")
    known = {str(idea["id"]) for idea in last["ideas"] if idea.get("changes")}
    if unknown := [idea for idea in body.ideas if idea not in known]:
        raise _invalid([f"'{idea}' is not one of the ideas that can be carried out here." for idea in unknown])
    changes = changes_of(last["ideas"], body.ideas)
    paths = {
        str(path)
        for path in (
            await session.execute(
                text("SELECT path FROM file_tree WHERE project_id = :p AND path = ANY(:f)"),
                {"p": plan.project_id, "f": [c["path"] for c in changes]},
            )
        ).scalars()
    }
    by_path = {f.path: f for f in plan.files}
    for change in changes:
        action: Literal["create", "replace"] = "replace" if change["path"] in paths else "create"
        if (file := by_path.get(change["path"])) is not None:
            file.include, file.action = True, action
        else:
            plan.files += [
                PlannedFile(path=change["path"], action=action, purpose=change["why"][:500], because="You chose it.")
            ]
    chosen = last | {"chosen": body.ideas, "changes": changes}
    await update_plan(session, plan_id=plan.id, history=[*plan.history[:-1], chosen], files=plan.files)
    updated = await load_plan(session, plan_id=plan.id)
    assert updated is not None
    return present(updated)


# ─── beside the user ──────────────────────────────────────────────────────────


class DidRequest(BaseModel):
    method: Literal["POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(max_length=400)
    status: int = Field(ge=100, le=599)


class ObserveRequest(BaseModel):
    project_id: uuid.UUID | None = None
    page: str = Field(default="/", max_length=400)
    did: list[DidRequest] = Field(default_factory=list, max_length=12)


class Said(BaseModel):
    who: Literal["user", "engineer"]
    text: str = Field(max_length=4000)


class AskRequest(BaseModel):
    #: Long enough for the output of a command, which is what people ask about.
    question: str = Field(min_length=2, max_length=20_000)
    project_id: uuid.UUID | None = None
    page: str = Field(default="/", max_length=400)
    #: The readiness finding the question is about.
    finding: str | None = Field(default=None, max_length=120)
    history: list[Said] = Field(default_factory=list, max_length=12)
    #: What they had said when the engineer asked back. An answer such as "the second one" means nothing without it.
    before: str = Field(default="", max_length=20_000)


class RuleRequest(BaseModel):
    #: What the rule should do, in the words of whoever asks for it.
    wish: str = Field(min_length=3, max_length=2000)
    #: The rule as it is, when it is to be changed.
    current: str = Field(default="", max_length=20_000)
    project_id: uuid.UUID | None = None
    #: The clock on the wall of whoever asks. "Friday" means theirs.
    time_zone: str = Field(default="UTC", max_length=64, pattern=r"^[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+){0,2}$")


async def _settings_of(
    session: AsyncSession, principal: Principal, project_id: uuid.UUID | None
) -> Mapping[str, Any] | None:
    if project_id is None:
        return None
    project = await load_visible_project(session, project_id=project_id, tenant_id=principal.tenant_id)
    settings = project.get("settings")
    return settings if isinstance(settings, Mapping) else None


async def _abilities_here(
    request: Request, session: AsyncSession, principal: Principal, project_id: uuid.UUID | None
) -> Abilities:
    here = project_id or uuid.UUID(int=0)
    return await load_abilities(
        session,
        project_id=here,
        principal=principal,
        memory=_memory(request),
        accounts=request.app.state.cloud_accounts,
    )


async def _being_deployed(session: AsyncSession, principal: Principal) -> bool:
    return bool(
        await session.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM autonomous_deployments r JOIN projects p ON p.id = r.project_id "
                "WHERE r.status = 'running' AND r.lease_expires_at > now() AND p.tenant_id IS NOT DISTINCT FROM CAST(:t AS uuid))"
            ),
            {"t": principal.tenant_id},
        )
    )


@router.post("/engineer/observe", summary="A remark on what the user just did, when it deserves one")
async def observe(
    body: ObserveRequest, request: Request, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    """Never an error for being unable to say something: a colleague who is silent must not break the page."""
    settings = await _settings_of(session, principal, body.project_id)

    def silent(why: str) -> dict[str, Any]:
        return {"remark": None, "why": why}

    model = everyday_model(request.app.state)
    if model is None:
        return silent("no_model")
    situation = await look_around(
        session,
        user_id=principal.user_id,
        project_id=body.project_id,
        settings=settings,
        page=body.page,
        did=[Did(d.method, d.path, d.status) for d in body.did],
    )
    if await _being_deployed(session, principal):
        # Nobody needs a remark then: the page shows each step. What the provider allows in a day is kept for a repair.
        return silent("deploying")
    memory = Memory(request.app.state.redis, str(principal.user_id))
    if await memory.resting():
        return silent("unavailable")
    digest = digest_of(situation, body.project_id)
    if await memory.seen(digest):
        return silent("nothing_new")
    if not await memory.may_speak():
        return silent("enough_for_now")
    abilities = await _abilities_here(request, session, principal, body.project_id)
    dossier = await load_project_dossier(session, project_id=body.project_id) if body.project_id else None
    # The connection goes back before the provider is asked, which can take half a minute.
    await session.commit()
    said = await memory.said()
    remark = await remark_on(
        model, situation, abilities=abilities, dossier=dossier, said=said, project_id=body.project_id
    )
    if remark is None:
        await memory.forget(digest)
        await memory.rest()
        return silent("unavailable")
    if not remark.worth_saying or says_it_again(remark.text, said):
        return silent("nothing_to_say")
    await memory.remember(remark.text)
    page = {"path": remark.open, "label": remark.open_label.strip() or "Open"} if remark.open else None
    return {
        "remark": {"kind": remark.kind, "text": remark.text, "because": remark.because, "open": page},
        "why": None,
    }


@router.post(
    "/engineer/rule",
    summary="Write a rule for changes from what it should do, tried on examples",
    response_class=StreamingResponse,
)
async def write_a_rule(
    body: RuleRequest, request: Request, principal: PrincipalDep, session: SessionDep
) -> StreamingResponse:
    """Nothing is kept here. The page shows the rule with the examples it was tried on, and `POST /policies` keeps it."""
    await _settings_of(session, principal, body.project_id)
    model = choose_model(request.app.state, None)
    names = await session.execute(
        text(
            "SELECT DISTINCT e.name FROM environments e JOIN projects p ON p.id = e.project_id WHERE "  # noqa: S608
            f"p.{tenant_clause(principal.tenant_id)} AND p.id = coalesce(CAST(:project AS uuid), p.id) ORDER BY e.name LIMIT 60"
        ),
        {"project": body.project_id, **tenant_params(principal.tenant_id)},
    )
    facts = RuleFacts(
        environments=tuple(str(name) for name in names.scalars()),
        time_zone=body.time_zone,
        now=datetime.now(UTC),
        current=body.current,
    )
    await session.commit()
    stream = Stream()
    stream.send(SSEEventType.STATUS, {"state": "thinking"})

    async def work() -> None:
        try:
            written = await write_rule(model, request.app.state.rule_book, wish=body.wish, facts=facts, watcher=stream)
            stream.send(SSEEventType.COMPLETE, {"state": "done", "rule": written.value})
        except EngineerError as error:
            stream.send(SSEEventType.ERROR, {"state": "engineer_failed", "detail": str(error)})
        except RulesUnavailableError:
            stream.send(
                SSEEventType.ERROR,
                {"state": "engineer_failed", "detail": "OPA does not answer, so no rule can be tried. Is it running?"},
            )
        except Exception:
            logger.exception("engineer: a rule could not be written")
            stream.send(
                SSEEventType.ERROR, {"state": "internal_error", "detail": "Something went wrong inside ForgeOps."}
            )
        finally:
            stream.queue.put_nowait(None)

    return stream.respond(request.app.state, work())


async def _around(session: AsyncSession, principal: Principal, project_id: uuid.UUID | None) -> str:
    """The names a step can use: the projects, where each of them is, and which of them is open."""
    rows = await session.execute(
        text(
            f"SELECT id, name, path, settings ->> 'repo_full_name' AS repository, archived_at FROM projects WHERE "  # noqa: S608
            f"{tenant_clause(principal.tenant_id)} ORDER BY updated_at DESC LIMIT 40"
        ),
        tenant_params(principal.tenant_id),
    )
    listed = [
        f"- '{row.name}' in the folder {row.path}{f', from {row.repository} on GitHub' if row.repository else ''}"
        f"{' (this one is open)' if row.id == project_id else ''}{' (archived)' if row.archived_at else ''}"
        for row in rows.all()
    ]
    return (
        f"\nTheir projects:\n{chr(10).join(listed) or '- none yet'}\nThe steps are about the one that is open until a step chooses or adds "
        "another. Two of them can have one name and be in different folders: when they name a folder, the project in that folder is meant, "
        "and when none is there, it is a new one for `add_project`.\n"
    )


def _on_their_github(question: str, names: list[str]) -> str:
    """Which repository they speak of. Only what fits their words is told to the model, and never the whole list."""
    meant = repositories_said(question, names)
    if meant.one:
        return f"\nThe project they speak of is their repository {meant.one} on GitHub: `add_project` gets exactly this one.\n"
    if meant.possible:
        return f"\nOn their GitHub these could be meant: {', '.join(meant.possible)}. When it is not clear which, ForgeOps asks them.\n"
    return (
        "\nNo repository on their GitHub has a name like their words. ForgeOps asks them which one it is.\n"
        if names
        else ""
    )


@router.post("/engineer/ask", summary="Ask the engineer about this project", response_class=StreamingResponse)
async def ask(body: AskRequest, request: Request, principal: PrincipalDep, session: SessionDep) -> StreamingResponse:
    settings = await _settings_of(session, principal, body.project_id)
    model = question_model(request.app.state)
    situation = await look_around(
        session, user_id=principal.user_id, project_id=body.project_id, settings=settings, page=body.page
    )
    abilities = await _abilities_here(request, session, principal, body.project_id)
    dossier = finding = plan = None
    now, pages = "", pages_for(body.project_id)
    if body.project_id is not None:
        plan = next(iter(await list_plans(session, project_id=body.project_id, limit=1)), None)
        now = await right_now(session, project_id=body.project_id, plan=plan)
        dossier = await load_project_dossier(session, project_id=body.project_id)
        if body.finding:
            readiness = await readiness_snapshot(session, project_id=body.project_id, settings=settings)
            finding = next((c for c in (readiness or {}).get("checks", []) if c["id"] == body.finding), None)
    now = "\n".join([now or "## RIGHT NOW\n", *await job_lines(session, user_id=principal.user_id)])
    around = await _around(session, principal, body.project_id)
    github: list[str] = []
    if comes_from_github(body.question):
        github = await their_repositories(request.app.state, session, principal)
        around += _on_their_github(body.question, github)
    elif not speaks_of_github(
        "\n".join([line.text for line in body.history if line.who == "user"][-4:] + [body.question])
    ):
        around += "\nThey did not say that it is on GitHub: it is one of their projects in ForgeOps, and no repository is fetched.\n"
    await session.commit()
    prompt = answer_instruction(
        situation,
        body.question,
        abilities=abilities,
        dossier=dossier,
        finding=finding,
        history=[(line.who, line.text) for line in body.history],
        pages=pages,
        now=now,
        around=around,
    )
    stream = Stream()
    stream.send(SSEEventType.STATUS, {"state": "thinking"})

    written = AsItIsWritten()

    async def show(text: str) -> None:
        if visible := written.feed(text):
            await stream.token(visible)

    async def work() -> None:
        try:
            result = await complete_when_available(
                model,
                prompt,
                on_token=show,
                on_thought=stream.thought,
                may_serve_from_cache=False,
                store_in_cache=False,
            )
            if result.ok and result.content:
                async with request.app.state.sessionmaker() as own:
                    await apply_tenant_context(own)
                    job = await job_of_answer(
                        own,
                        model,
                        result.content,
                        question=f"{body.before}\n{body.question}".strip(),
                        principal=principal,
                        project_id=body.project_id,
                        state=request.app.state,
                        said_before=[line.text for line in body.history if line.who == "user"][-4:],
                    )
                    await own.commit()
                question = question_of(result.content) if job is None else None
                if question is not None:
                    question = with_real_repositories(question, f"{body.before}\n{body.question}", github)
                answer = visible_part(result.content) or ("" if question else "I am on it.")
                if job is None and wants_something(result.content):
                    # Its words promise what it could not put into steps. Nobody should wait for that.
                    answer = NOT_BEGUN
                stream.send(
                    SSEEventType.COMPLETE, {"state": "done", "answer": answer, "job": job, "question": question}
                )
            else:
                detail = plain_reason("; ".join(result.failure_reasons))
                stream.send(SSEEventType.ERROR, {"state": "engineer_failed", "detail": detail})
        except Exception:
            logger.exception("engineer: a question could not be answered")
            stream.send(
                SSEEventType.ERROR, {"state": "internal_error", "detail": "Something went wrong inside ForgeOps."}
            )
        finally:
            stream.queue.put_nowait(None)

    return stream.respond(request.app.state, work())
