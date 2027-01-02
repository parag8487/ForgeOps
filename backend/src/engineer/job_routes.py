# SPDX-License-Identifier: Apache-2.0
"""The jobs of the engineer: which there are, what comes next in one, and thinking about what went wrong."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal
from ..auth.principal import Principal
from ..core.db import get_session
from ..core.errors import problem
from ..core.model_choice import question_model
from ..core.model_port import ArtifactModelPort, plain_reason
from ..core.places import places_said
from ..core.plan_store import list_plans
from ..core.project_dossier import load_project_dossier
from ..core.project_source import EMPTY, UNREAD, project_source
from ..core.repository_names import (
    Meant,
    comes_from_github,
    could_name_one,
    repositories_said,
    repository_meant,
    speaks_of_github,
)
from ..core.structured_output import ask_structured
from ..core.tenancy import tenant_clause, tenant_params
from .acting import block_of, is_unreadable
from .catalogue import (
    CATALOGUE,
    Draft,
    asks_instead_of_guessing,
    draft_of,
    goes_further,
    held_against,
    how_to_act,
    is_on_github,
    meant_by_name,
    settle_folder,
    stays_with_their_projects,
    taken_from_github,
    which_project,
    with_what_it_needs,
    without_made_up_folders,
)
from .catalogue import step as new_step
from .in_words import in_their_words
from .jobs import (
    Did,
    Job,
    being_solved,
    change_steps,
    go_on,
    jobs_of,
    load_job,
    make_job,
    save_job,
    shown,
    what_is_there,
)
from .right_now import HOW_IT_WORKS, right_now
from .solving import NewStep, Rescue, as_steps, rescue_instruction, rescue_problems
from .thinking import PERSONA

logger = logging.getLogger(__name__)
#: How much of the project is read to find the cause of an error.
_CODE: Final = 120_000
router = APIRouter(prefix="/api/v1/engineer/jobs", tags=["engineer"], dependencies=[Depends(require_principal)])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
PrincipalDep = Annotated[Principal, Depends(require_principal)]


class DidRequest(BaseModel):
    """What came of the calls the page was told to make."""

    token: str = Field(max_length=16)
    ok: bool
    kept: dict[str, str] = Field(default_factory=dict, max_length=12)
    #: The last part of the problem's type, such as `device-not-connected`.
    code: str = Field(default="", max_length=80)
    status: int = Field(default=0, ge=0, le=599)
    detail: str = Field(default="", max_length=8000)


class GoRequest(BaseModel):
    #: The tab that is at it. One tab drives a job, and the others watch.
    by: str = Field(min_length=4, max_length=40)
    #: What the user pressed: start, pause, resume, stop, skip, or one of the words that were offered.
    word: str = Field(default="", max_length=120)
    #: What the user typed instead of pressing one of them.
    said: str = Field(default="", max_length=500)
    did: DidRequest | None = None


async def _mine(session: AsyncSession, principal: Principal, job_id: uuid.UUID) -> Job:
    job = await load_job(session, job_id, user_id=principal.user_id, lock=True)
    if job is None or job.tenant_id != principal.tenant_id:
        raise problem("resource-absent", detail="There is no such job.")
    return job


@router.get("", summary="What the engineer has done and is doing for you")
async def read_jobs(
    principal: PrincipalDep, session: SessionDep, active: bool = False, limit: int = 20
) -> dict[str, Any]:
    jobs = await jobs_of(session, user_id=principal.user_id, active=active, limit=max(1, min(limit, 100)))
    return {"jobs": [shown(job) for job in jobs]}


@router.post("/{job_id}/go", summary="Say what was done, and hear what comes next")
async def go(
    job_id: uuid.UUID, body: GoRequest, request: Request, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    job = await _mine(session, principal, job_id)
    if job.status in {"proposed", "running"} and job.step is not None:
        # GitHub may have been connected only a moment ago, by an earlier step of this job.
        await find_repositories(request.app.state, session, principal, [job.step], job.question)
    did = Did(**body.did.model_dump()) if body.did else None
    word = body.word
    if body.said.strip() and job.status == "running":
        word = await in_their_words(
            request.app.state,
            session,
            job,
            body.said.strip(),
            names=await their_repositories(request.app.state, session, principal)
            if job.step is not None and job.step.get("asking") in {"repository", "project"}
            else [],
        )
    if word == "github" and job.status == "running" and job.step is not None and job.step["do"] == "use_project":
        await _now_on_github(request.app.state, session, principal, job)
        word = ""
    answer = await go_on(session, job, by=body.by, word=word, did=did)
    await save_job(session, job)
    return answer


@router.post("/{job_id}/solve", summary="Find out why a step failed, and change the steps")
async def solve(job_id: uuid.UUID, request: Request, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    job = await _mine(session, principal, job_id)
    if job.status != "running" or not job.document.get("unsolved") or being_solved(job):
        return shown(job)
    if await _look_on_github(request.app.state, session, principal, job):
        await save_job(session, job)
        return shown(job)
    job.document["solving"] = datetime.now(UTC).isoformat()
    await save_job(session, job)
    plan, now = None, HOW_IT_WORKS
    if job.project_id is not None:
        plan = next(iter(await list_plans(session, project_id=job.project_id, limit=1)), None)
        now = f"{HOW_IT_WORKS}\n\n{await right_now(session, project_id=job.project_id, plan=plan)}"
    dossier = await load_project_dossier(session, project_id=job.project_id) if job.project_id else None
    code = dossier.render(budget_chars=_CODE) if dossier is not None else ""
    project = "\n\n".join(one for one in (code, _plan_text(plan)) if one)
    failed = job.step
    assert failed is not None  # an unsolved job stands at the step that failed
    instruction = rescue_instruction(
        persona=PERSONA,
        goal=job.goal,
        question=job.question,
        steps=job.steps,
        at=job.at,
        now=now,
        project=project,
    )
    # The row is let go before the model is asked, which can take a minute. `solving` keeps a second question away.
    await session.commit()
    try:
        answer = await ask_structured(
            question_model(request.app.state),
            instruction=instruction,
            schema=Rescue,
            check=lambda rescue: rescue_problems(rescue, failed, job.steps),
        )
        rescue, failure = answer.value, plain_reason(answer.failure or "")
    except Exception:
        logger.exception("engineer: an error of a job could not be thought about")
        rescue, failure = None, "Something went wrong inside ForgeOps."

    job = await _mine(session, principal, job_id)
    job.document.pop("solving", None)
    if job.status == "running" and job.document.pop("unsolved", None):
        await _apply(session, job, rescue, failure)
    await save_job(session, job)
    return shown(job)


async def _now_on_github(state: Any, session: AsyncSession, principal: Principal, job: Job) -> None:
    """They were asked, and said that it is on their GitHub. What fits their words is taken or offered."""
    asked = job.step
    if asked is None:
        return
    wanted = str(asked["args"].get("project") or "")
    names = await their_repositories(state, session, principal)
    meant = repository_meant(wanted, names) if wanted else repositories_said(job.question, names)
    for said in (wanted, job.question):
        if not meant.possible:
            meant = repositories_said(said, names)
    fetch = new_step("add_project", {"repository": meant.one} if meant.one else {}, because=_FROM_GITHUB)
    if not meant.one:
        fetch["kept"] = {"looked": bool(names), "some_fit": bool(meant.possible)}
        if names:
            fetch["kept"]["repositories"] = list(meant.possible) or names[:6]
        fetch["label"] = "Get your project from GitHub"
    there = await what_is_there(session, principal.user_id, principal.tenant_id, job.project_id)
    change_steps(job, [*with_what_it_needs([fetch], there), *job.steps[job.at + 1 :]], "I look on your GitHub.")


async def _look_on_github(state: Any, session: AsyncSession, principal: Principal, job: Job) -> bool:
    """An empty folder is no end: the project is somewhere, and for most people that is their GitHub. Nobody is told to put
    files into a folder before it was looked there."""
    failed = job.step
    if failed is None or not failed["tries"] or failed["tries"][-1]["code"] != "empty-folder" or job.project_id is None:
        return False
    if any(one["do"] == "add_project" and one.get("because") == _FROM_GITHUB for one in job.steps):
        return False
    source, names = await project_source(session, job.project_id), await their_repositories(state, session, principal)
    if source is None or not names:
        return False
    title = await session.scalar(text("SELECT name FROM projects WHERE id = :p"), {"p": job.project_id})
    meant = repositories_said(job.question, names)
    if not meant.one and not meant.possible:
        meant = repository_meant(str(title or "-"), names)
    fetch = new_step(
        "add_project",
        {"folder": source.folder} | ({"repository": meant.one} if meant.one else {}),
        because=_FROM_GITHUB,
    )
    found = f"{meant.one} is on your GitHub, so I get it from there."
    if meant.one and not speaks_of_github(job.question):
        # Nobody said GitHub. It is offered, and not simply fetched.
        fetch["args"] = {"folder": source.folder}
        meant = Meant(possible=(meant.one,))
    if not meant.one:
        found = "I look on your GitHub."
        fetch["kept"] = {
            "looked": True,
            "repositories": list(meant.possible) or names[:6],
            "why": f"There is nothing in {source.folder}. Which of your repositories on GitHub belongs there?",
        }
        fetch["label"] = "Get your project from GitHub"
    rest = [new_step(one["do"], one["args"]) for one in job.steps[job.at :]]
    change_steps(job, [fetch, *rest], f"The folder {source.folder} is empty. {found}")
    job.document.pop("unsolved", None)
    return True


_FROM_GITHUB: Final = "The folder on your computer is empty."


async def _apply(session: AsyncSession, job: Job, rescue: Rescue | None, failure: str) -> None:
    failed = job.step
    assert failed is not None
    error = failed["tries"][-1]["error"] if failed["tries"] else failed["say"]
    if rescue is None or not rescue.solvable:
        failed["state"] = "failed"
        said = (
            f"{rescue.say} {rescue.left_for_the_user}" if rescue else f"{error} I could not think about it: {failure}"
        )
        failed["say"] = rescue.say if rescue else error
        job.end("failed", said.strip())
        return
    steps, _ = as_steps(rescue)
    steps = with_what_it_needs(steps, await what_is_there(session, job.user_id, job.tenant_id, job.project_id))
    failed["say"] = rescue.say
    if goes_further(steps, job.steps):
        job.document["proposal"] = {"say": rescue.say, "steps": steps}
    else:
        change_steps(job, steps, rescue.say)


def _plan_text(plan: Any) -> str:
    if plan is None or not plan.delivery:
        return ""
    steps = "\n".join(f"- {one.kind}: {one.title}. {one.what_happens}" for one in plan.delivery)
    history = "\n".join(f"- {one.get('cause') or one.get('summary') or ''}" for one in plan.history[-3:])
    return f"## THE PLAN OF THE DEPLOYMENT\n\n{steps}\n" + (f"\nRepaired in it so far:\n{history}\n" if history else "")


# ─── from an answer to a job ──────────────────────────────────────────────────


class _Steps(BaseModel):
    steps: list[NewStep] = Field(max_length=20)


async def job_of_answer(
    session: AsyncSession,
    model: ArtifactModelPort,
    answer: str,
    *,
    question: str,
    principal: Principal,
    project_id: uuid.UUID | None,
    state: Any = None,
    said_before: Sequence[str] = (),
) -> dict[str, Any] | None:
    """The job an answer asks for. Words that are not in the catalogue go back to the model once, with what is wrong."""
    wanted = block_of(answer)
    if wanted is None and is_unreadable(answer):
        asked_again = await ask_structured(
            model,
            instruction=f"{how_to_act()}\n\nThe user said: {question}\n\nYou answered: {answer[:4000]}\n"
            "The block at its end is no valid JSON. Name the same steps again.",
            schema=_Steps,
            attempts=2,
        )
        wanted = _wanted(asked_again.value) if asked_again.value is not None else None
    if wanted is None:
        return None
    folders = await _folders(session, principal)
    draft = draft_of(wanted)
    mine = await _project_names(session, principal)
    nowhere = _project_that_is_not_there(draft.steps, list(mine.values()))
    question = await _with_what_was_tried(session, principal, question, draft.steps)
    here, empty = await _what_is_open(session, project_id)
    open_one = mine.get(project_id, "") if project_id else ""
    if not is_on_github("\n".join([*said_before, question]), list(mine.values())):
        stays_with_their_projects(draft.steps, list(mine.values()), open_one, question)
    deploys = any(one["do"] == "deploy" for one in draft.steps)
    names = await their_repositories(state, session, principal) if speaks_of_github(question) else []
    if not taken_from_github(question, draft.steps, names, here=here, empty_folder=empty, projects=list(mine.values())):
        found = meant_by_name(
            question,
            draft.steps,
            list(mine.values()),
            open_one,
            names,
            empty_folder=empty,
        )
        if nowhere is not None and not found:
            draft.steps.insert(0, nowhere)  # the step itself says that there is none, and offers the others
    without_made_up_folders(draft.steps, "\n".join([*said_before, question]), [empty] if empty else [])
    settle_folder(draft.steps, question, folders)
    draft.wrong += held_against(question, draft.steps, folders, before="\n".join(said_before))
    if draft.wrong:
        await session.commit()
        put_right = await ask_structured(
            model,
            instruction=f"{how_to_act()}\n\nThe user said: {question}\n\nThese were your steps: {wanted.get('steps')}\n"
            f"They cannot be used: {'; '.join(draft.wrong)}. Name all the steps again, the right ones.",
            schema=_Steps,
            check=lambda value: _still_wrong(value, question, folders),
            attempts=2,
        )
        if put_right.value is not None:
            again = draft_of(_wanted(put_right.value))
            taken_from_github(question, again.steps, names, here=here, empty_folder=empty, projects=list(mine.values()))
            without_made_up_folders(again.steps, "\n".join([*said_before, question]), [empty] if empty else [])
            settle_folder(again.steps, question, folders)
            held_against(question, again.steps, folders, before="\n".join(said_before))
            draft = Draft(draft.goal, draft.asked, again.steps)
        else:
            draft.steps = []
    if not draft.steps:
        return None
    await find_repositories(state, session, principal, draft.steps, question)
    if project_id is None:
        project_id = await _only_project(session, principal)
        if len(mine) > 1:
            last = next(iter(await jobs_of(session, user_id=principal.user_id, limit=1)), None)
            before = [last.question, str(last.document.get("project_name", ""))] if last is not None else []
            asks_instead_of_guessing(draft.steps, "\n".join([*before, *said_before, question]))
        said = any(one["do"] in {"use_project", "add_project"} for one in draft.steps)
        if deploys and not said and (project_id is None or could_name_one(question)):
            draft.steps.insert(0, which_project())
    job = await make_job(
        session,
        draft,
        question=question,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        project_id=project_id,
    )
    return shown(job)


#: "Also to Cloudflare" adds to what was asked for. A sentence that names its places without such a word stands for itself.
def _project_that_is_not_there(steps: list[dict[str, Any]], names: list[str]) -> dict[str, Any] | None:
    """Takes out the step that goes to a project nobody has. A model makes the name up out of a word of the sentence, and
    what is meant then is looked for again: on GitHub, in the sentence before, among their projects."""
    wrong = next((one for one in steps if one["do"] == "use_project"), None)
    if wrong is None or len(steps) < 2:
        return None
    wanted = str(wrong["args"].get("project") or "")
    if not wanted or repository_meant(wanted, [f"/{name}" for name in names]).possible:
        return None
    steps.remove(wrong)
    return wrong


_ADDS: Final = re.compile(r"\b(?:also|too|as well|additionally|in addition|plus|bhi)\b", re.I)


async def _with_what_was_tried(
    session: AsyncSession, principal: Principal, question: str, steps: list[dict[str, Any]]
) -> str:
    """ "The repository is called Portfolio" puts right what was asked for a minute ago, and says none of the rest again.

    So a sentence that deploys and names no place is read together with the one whose job did not work out.
    """
    if any(one["do"] == "use_project" for one in steps) or (places_said(question) and not _ADDS.search(question)):
        return question
    if not any(one["do"] in {"deploy", "add_project", "read_project"} for one in steps):
        return question
    jobs = await jobs_of(session, user_id=principal.user_id, limit=1)
    last = jobs[0] if jobs else None
    if last is None or last.status not in {"failed", "stopped", "proposed"} or last.updated_at is None:
        return question
    if datetime.now(UTC) - last.updated_at > timedelta(hours=1) or question in last.question:
        return question
    return f"{last.question}\n{question}"


async def _what_is_open(session: AsyncSession, project_id: uuid.UUID | None) -> tuple[str, str]:
    """The repository of the project that is open, and its folder when there is nothing in it."""
    source = await project_source(session, project_id) if project_id is not None else None
    if source is None:
        return "", ""
    return source.repository, source.folder if source.state in {EMPTY, UNREAD} and not source.repository else ""


async def their_repositories(state: Any, session: AsyncSession, principal: Principal) -> list[str]:
    """`owner/name` of everything on their GitHub, the one that was worked on last first. Empty when it cannot be asked."""
    links = getattr(state, "github_link_service", None)
    if links is None or principal.user_id is None:
        return []
    try:
        listing, _ = await links.repositories(session, user_id=principal.user_id, tenant_id=principal.tenant_id)
    except Exception as error:  # noqa: BLE001 - not connected yet, or GitHub is away: the step itself says so
        logger.info("the repositories on GitHub could not be listed: %s", type(error).__name__)
        return []
    return [str(one.full_name) for one in listing]


_WHICH_ONE: Final = re.compile(r"\brepo(?:sitory|sitories|s)?\b|\bprojects?\b", re.I)


def with_real_repositories(question: dict[str, Any] | None, said: str, names: Sequence[str]) -> dict[str, Any] | None:
    """A question about which repository is meant offers the ones that are on their GitHub. A model that does not know them
    offers what it has, such as the projects in ForgeOps."""
    if question is None or not names or not comes_from_github(said) or not _WHICH_ONE.search(question["ask"]):
        return question
    meant = repositories_said(said, names)
    if meant.possible:
        return question | {"options": list(meant.possible), "many": False}
    return {
        "ask": "I find no repository on your GitHub that is called like that. Which one do you mean?",
        "options": list(names[:6]),
        "many": False,
    }


async def find_repositories(
    state: Any, session: AsyncSession, principal: Principal, steps: list[dict[str, Any]], question: str
) -> None:
    """Put the real name of a repository where a step only has the words for it, from the user's own list on GitHub.

    When several fit, or none, the step keeps what there is to choose from, and asks when its turn comes.
    """
    open_ones = [
        one
        for one in steps
        if one["do"] == "add_project" and one["args"].get("repository") and not one["kept"].get("looked")
    ]
    if not open_ones or not (names := await their_repositories(state, session, principal)):
        return
    for one in open_ones:
        said = one["args"]["repository"]
        one["kept"]["looked"] = True
        if "/" in said and said.lower() in question.lower() and said not in names:
            continue  # somebody else's, and they wrote its whole name themselves
        meant = repository_meant(said, names)
        if meant.one:
            one["args"] = one["args"] | {"repository": meant.one}
            one["label"] = CATALOGUE["add_project"].called(one["args"])
        else:
            one["kept"]["repositories"] = list(meant.possible) or names[:6]
            one["kept"]["some_fit"] = bool(meant.possible)


def _wanted(value: _Steps) -> dict[str, Any]:
    return {"steps": [{"do": one.do, "with": one.named()} for one in value.steps]}


def _still_wrong(value: _Steps, question: str, folders: list[str]) -> list[str]:
    again = draft_of(_wanted(value))
    return [*again.wrong, *held_against(question, again.steps, folders)]


async def _project_names(session: AsyncSession, principal: Principal) -> dict[uuid.UUID, str]:
    rows = await session.execute(
        text(f"SELECT id, name FROM projects WHERE archived_at IS NULL AND {tenant_clause(principal.tenant_id)}"),  # noqa: S608
        tenant_params(principal.tenant_id),
    )
    return {row.id: str(row.name) for row in rows}


async def _folders(session: AsyncSession, principal: Principal) -> list[str]:
    """Where their projects are. Somebody who names one of these folders means the project in it."""
    rows = await session.execute(
        text(f"SELECT path FROM projects WHERE archived_at IS NULL AND {tenant_clause(principal.tenant_id)}"),  # noqa: S608
        tenant_params(principal.tenant_id),
    )
    return [str(path) for path in rows.scalars() if path]


async def _only_project(session: AsyncSession, principal: Principal) -> uuid.UUID | None:
    """The project that is meant when there is only one."""
    rows = await session.execute(
        text(f"SELECT id FROM projects WHERE archived_at IS NULL AND {tenant_clause(principal.tenant_id)} LIMIT 2"),  # noqa: S608
        tenant_params(principal.tenant_id),
    )
    found = list(rows.scalars())
    return found[0] if len(found) == 1 else None
