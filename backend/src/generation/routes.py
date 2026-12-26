# SPDX-License-Identifier: Apache-2.0
"""Runs: writing the files of an approved plan, and submitting them for approval.

A run takes a plan and nothing else. The prompt, the files, the model and the project all come from it, so the browser and
the automatic worker cannot ask for different things. What the run writes goes to the governance chokepoint as a change
set; nothing here touches a workspace.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Mapping, Sequence
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.dependencies import require_principal
from ..auth.principal import Principal
from ..core.db import apply_tenant_context, get_session
from ..core.errors import forbidden_problem, problem
from ..core.lessons import NOTHING, LessonPort, Taught
from ..core.model_choice import choose_model, model_choices
from ..core.needed_values import with_needed_values
from ..core.plan_contract import PlannedFile, included_files, steps_that_can_run, waived_findings
from ..core.plan_store import PlanState, load_plan, update_plan
from ..core.plan_work import claim, release, respond, signs_of_life
from ..core.project_dossier import ProjectDossier, load_project_dossier
from ..core.repair_text import repair_situation
from ..core.score_change import score_change
from ..core.sse import SSE_MEDIA_TYPE, SSEEventType, format_event
from ..core.tenancy import load_visible_project
from ..governance.chokepoint import ChangeItemRequest, GovernanceChokepoint, MutationRequest
from .service import GenerationOutcome, GenerationService, WritingOrder

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/generation",
    tags=["generation"],
    dependencies=[Depends(require_principal)],
)


class GenerationRequest(BaseModel):
    """Which plan to write files for."""

    model_config = {"extra": "forbid"}

    plan_id: uuid.UUID
    #: Rewrite only the files the newest diagnosis names, instead of the whole plan.
    repair: bool = False
    #: Where the change is destined. Passed straight to the chokepoint and not defaulted here: `approval.rego` answers
    #: `require_approval` when it is absent, so leaving it out means a human reviews it.
    environment: str | None = Field(default=None, max_length=32)


#: What a plan says while its files are being written.
_WRITING: Final = "writing_files"


def _progress(run_id: uuid.UUID, state: str, **extra: object) -> bytes:
    """A `progress` frame naming the phase the run is in, so a silent screen is never ambiguous."""
    return format_event(SSEEventType.PROGRESS, {"run_id": str(run_id), "state": state, **extra}).encode("utf-8")


def _phase_description(outcome: GenerationOutcome) -> str:
    """Which phase a run was in when it stopped, from what it had recorded so far."""
    if "context_seconds" not in outcome.timings:
        return "reading the project"
    if not outcome.attempts:
        return "the model was writing the files"
    return f"the model was working on attempt {len(outcome.attempts) + 1} after {len(outcome.attempts)} finished attempt(s)"


async def _abandon_run(
    sessionmaker: Any,
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    outcome: GenerationOutcome,
    reason: str,
    started: float,
) -> None:
    """Close a run that did not finish as `failed`, with the reason and whatever evidence it gathered.

    Guarded by `status = 'running'` so a run that DID finish is never rewritten, and executed on a fresh
    session when one can be made, because the request's session may be what failed.
    """
    outcome.timings["total_seconds"] = round(time.monotonic() - started, 3)
    params = {
        "id": run_id,
        "reason": reason[:2000],
        "attempts": json.dumps(outcome.attempts),
        "timings": json.dumps(outcome.timings),
        "iterations": min(outcome.iterations_used, 3),
    }
    statement = text(
        "UPDATE generation_runs SET status = 'failed', failure_reason = :reason, "
        "attempts = CAST(:attempts AS jsonb), timings = CAST(:timings AS jsonb), "
        "iterations_used = :iterations, finished_at = now() WHERE id = :id AND status = 'running'"
    )
    try:
        if sessionmaker is not None:
            async with sessionmaker() as fresh:
                await fresh.execute(statement, params)
                await fresh.commit()
        else:
            await session.rollback()
            await session.execute(statement, params)
            await session.commit()
    except Exception:  # noqa: BLE001 - the startup reaper is the backstop for a write that cannot land
        logger.exception("generation: could not record run %s as failed", run_id)


async def reap_orphaned_runs(session: AsyncSession, *, older_than_seconds: float) -> int:
    """Mark runs left `running` by a previous process as `failed`. Returns how many were closed.

    A run streams inside its HTTP request, so no run survives the process that served it; one still
    `running` past the deadline is an orphan, not a slow run. Called once at startup.
    """
    result = await session.execute(
        text(
            "UPDATE generation_runs SET status = 'failed', finished_at = now(), "
            "failure_reason = COALESCE(failure_reason, "
            "'Orphaned: the run never reached a terminal state (the stream was abandoned or the backend "
            "restarted before it finished). Recorded as failed at startup; no artifacts were submitted.') "
            "WHERE status = 'running' AND created_at < now() - make_interval(secs => :age)"
        ),
        {"age": older_than_seconds},
    )
    await session.commit()
    return int(getattr(result, "rowcount", 0) or 0)


def _chokepoint(request: Request) -> GovernanceChokepoint:
    chokepoint = getattr(request.app.state, "governance_chokepoint", None)
    if chokepoint is None:
        # A composition error, not a fact about the caller — the same reasoning
        # `require_principal` applies to a missing verifier.
        raise RuntimeError(
            "app.state.governance_chokepoint is not composed; generation submits its artifacts "
            "through it (design §11.6). create_app() must build it in the lifespan."
        )
    return chokepoint


class GenerationEventEnvelope(BaseModel):
    """One SSE frame this endpoint emits, published so the vocabulary is machine-readable.

    Declared as a response model even though the response is a `StreamingResponse` and no single
    frame is "the" body. The reason is not documentation for its own sake: without a model
    referencing `SSEEventType`, the enum appears nowhere in `openapi.json`, and a client has no
    checkable source for the event names — which is precisely how a producer came to emit
    `run_start`, `token_chunk` and `run_complete` for a whole phase without anything noticing.

    `frontend/__tests__/sse-vocabulary.test.ts` reads this enum out of the generated schema and
    asserts the browser's list is exactly equal to it. That comparison is what makes the two ends
    unable to drift apart silently; a client-side test checking its own list against a copy of
    itself would have been as blind as the backend property was.
    """

    event: SSEEventType = Field(description="One of §7.4's six event types; no others are emitted.")
    data: dict[str, object] = Field(
        description="The JSON payload, encoded on a single line because newlines separate frames."
    )


def _order_for(
    plan: PlanState, dossier: ProjectDossier, *, repair: bool, remembered: str = "", taught: Taught = NOTHING
) -> WritingOrder:
    """What this run is asked to write: the approved files, or the ones the newest diagnosis says have to change."""
    brief = "\n\n".join(part for part in (plan.brief or "", remembered, taught.text) if part)
    delivery = tuple(steps_that_can_run(plan.delivery, plan.files))
    if not repair:
        return WritingOrder(
            brief=brief,
            files=tuple(included_files(plan.files)),
            dossier=dossier,
            delivery=delivery,
            drafts=plan.drafts,
            taught=taught,
        )
    changes = {str(c["path"]): str(c["why"]) for c in plan.history[-1].get("changes") or []}
    known = {f.path: f for f in plan.files}
    files = tuple(known.get(path) or PlannedFile(path=path, purpose=why[:500]) for path, why in changes.items())
    return WritingOrder(
        brief=brief,
        files=files,
        dossier=dossier,
        delivery=delivery,
        complaints={path: [why] for path, why in changes.items()},
        previous={path: dossier.bodies[path] for path in changes if path in dossier.bodies},
        situation=repair_situation(plan.history),
        taught=taught,
    )


@router.post(
    "/runs",
    summary="Write the files of an approved plan, streaming progress as SSE",
    response_class=StreamingResponse,
    responses={
        200: {
            "model": GenerationEventEnvelope,
            "content": {SSE_MEDIA_TYPE: {}},
            "description": (
                "An SSE stream of §7.4 events. The schema describes ONE frame, not the whole body: `status`, then "
                "`progress`, `token` and `validation` in any number, then exactly one of `complete` or `error`."
            ),
        }
    },
)
async def create_generation_run(
    body: GenerationRequest,
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> StreamingResponse:
    """Stream one run, store it, and submit what it wrote for approval."""
    plan = await load_plan(session, plan_id=body.plan_id)
    await load_visible_project(
        session, project_id=plan.project_id if plan is not None else uuid.UUID(int=0), tenant_id=principal.tenant_id
    )
    assert plan is not None  # an absent plan names a project nobody can see
    if not plan.reached("briefed") or not plan.brief:
        raise problem("plan-not-ready", detail="Generate the prompt first; the files are written from it.")
    if body.repair and not (plan.history and plan.history[-1].get("changes")):
        raise problem("plan-not-ready", detail="There is no diagnosis that names a file to change.")
    if not body.repair and not included_files(plan.files):
        raise problem("plan-not-ready", detail="The plan has no files to write.")

    paired = await session.execute(
        text("SELECT 1 FROM agent_devices WHERE project_id = :p AND status = 'active' LIMIT 1"), {"p": plan.project_id}
    )
    if paired.first() is None:
        # Said now rather than after the model has written everything: only the agent can put files into the project.
        raise problem(
            "device-not-connected",
            detail="No ForgeOps agent is paired with this project, and the agent is what writes the files. Pair one, then write the files.",
        )

    state = request.app.state
    # Resolved before the stream, so a model that cannot be called is a message on the page and not a failed run.
    service = GenerationService(
        model=choose_model(state, plan.endpoint_id), references=getattr(state, "reference_checker", None)
    )
    chokepoint = _chokepoint(request)
    deadline_seconds = float(getattr(state.settings, "generation_run_deadline_seconds", 2400.0))
    sessionmaker = getattr(state, "sessionmaker", None)
    run_id = uuid.uuid4()
    outcome = GenerationOutcome(run_id=run_id)
    frames: asyncio.Queue[bytes | None] = asyncio.Queue()
    await claim(session, plan_id=plan.id, label=_WRITING)

    async def work() -> None:
        """The run, which goes on when nobody reads what it says. It needs a session that outlives the request."""
        nonlocal session
        async with sessionmaker() as session:
            try:
                await apply_tenant_context(session)
                async with signs_of_life(sessionmaker, plan_id=plan.id, label=_WRITING):
                    async for frame in stream():
                        frames.put_nowait(frame)
            except Exception:
                logger.exception("generation: run %s ended without a result", run_id)
                await session.rollback()
            finally:
                with contextlib.suppress(Exception):
                    await release(session, plan_id=plan.id, label=_WRITING)
                frames.put_nowait(None)

    async def stream() -> AsyncGenerator[bytes]:
        started = time.monotonic()
        # The row exists before the first frame, so a run that crashes still leaves a trace.
        await _insert_run(session, run_id=run_id, plan=plan, principal=principal, service=service)
        finished = False
        inner = _run_stream(started)
        try:
            # `wait_for(anext(...))` and not a timeout around the loop: a scope that spans a `yield` can fire while this
            # generator is suspended in the client's send, and would cancel the response rather than the run.
            while True:
                remaining = started + deadline_seconds - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    chunk = await asyncio.wait_for(anext(inner), timeout=remaining)
                except StopAsyncIteration:
                    break
                yield chunk
            finished = True
        except TimeoutError:
            reason = f"The run was stopped after {int(deadline_seconds)} seconds while {_phase_description(outcome)}. Try again, or choose another model."
            await _abandon_run(sessionmaker, session, run_id=run_id, outcome=outcome, reason=reason, started=started)
            finished = True
            yield format_event(
                SSEEventType.ERROR, {"run_id": str(run_id), "state": "deadline_exceeded", "detail": reason}
            ).encode()
        finally:
            with contextlib.suppress(Exception):
                await inner.aclose()
            if not finished:
                # Something raised, or the server is stopping. Shielded, so the cancellation that got us here cannot also
                # cancel the write that records it.
                reason = f"The run was abandoned while {_phase_description(outcome)}, because the server stopped it."
                await asyncio.shield(
                    _abandon_run(sessionmaker, session, run_id=run_id, outcome=outcome, reason=reason, started=started)
                )

    async def _run_stream(started: float) -> AsyncGenerator[bytes]:
        async def end(event: SSEEventType, data: dict[str, Any]) -> bytes:
            await release(session, plan_id=plan.id, label=_WRITING)  # before anybody hears that it is over
            return format_event(event, {"run_id": str(run_id), "plan_id": str(plan.id), **data}).encode()

        yield _progress(run_id, "reading_project")
        dossier = await load_project_dossier(session, project_id=plan.project_id)
        if dossier is None:
            outcome.status, outcome.failure_reason = (
                "failed",
                "This project has not been scanned, so there is nothing to write files for.",
            )
            await _finish_run(session, run_id=run_id, outcome=outcome)
            yield await end(SSEEventType.ERROR, {"state": "failed", "detail": outcome.failure_reason})
            return
        remembered = await _remembered(request, session, plan.project_id)
        lessons: LessonPort | None = getattr(request.app.state, "lessons", None)
        taught = (
            await lessons.for_plan(session, plan=plan, dossier=dossier, writing=not body.repair) if lessons else NOTHING
        )
        await session.commit()  # nothing may hold a transaction open while the model thinks
        outcome.timings["context_seconds"] = round(time.monotonic() - started, 3)

        order = _order_for(plan, dossier, repair=body.repair, remembered=remembered, taught=taught)
        async for frame in service.write(order, outcome=outcome):
            yield frame.encode("utf-8")

        outcome.timings["total_seconds"] = round(time.monotonic() - started, 3)
        await _finish_run(session, run_id=run_id, outcome=outcome)
        if not outcome.validation_passed:
            await update_plan(
                session,
                plan_id=plan.id,
                drafts=outcome.drafts,
                problem=outcome.failure_reason,
                # A correction that failed leaves the plan with the files that are in the project.
                generation_run_id=plan.generation_run_id if body.repair else run_id,
            )
            await session.commit()
            yield await end(
                SSEEventType.ERROR,
                {
                    "state": "failed",
                    "detail": outcome.failure_reason or "The files could not be written.",
                    "kept": sorted(outcome.drafts),
                },
            )
            return

        written = {f.path: f.content for f in outcome.files}
        changed = {path: content for path, content in written.items() if dossier.bodies.get(path) != content}
        await update_plan(
            session,
            plan_id=plan.id,
            stage="generated",
            drafts={},
            problem=None,
            generation_run_id=run_id,
            # The files know what they have no value for. The plan was made before they were written.
            delivery=with_needed_values(plan.delivery, {**dossier.bodies, **written}),
            history=[*plan.history[:-1], plan.history[-1] | {"corrected_by": str(run_id)}]
            if body.repair
            else plan.history,
        )
        done = {
            "files": list(written),
            "notes": outcome.notes,
            "dropped": outcome.dropped,
            "reviewed": outcome.reviewed,
            "completion_tokens": outcome.completion_tokens,
            "endpoint_id": outcome.endpoint_id,
            "timings": outcome.timings,
            "readiness": score_change(
                changed, paths=dossier.paths, bodies=dossier.bodies, not_needed=waived_findings(plan.left_out)
            ).as_dict(),
        }
        if not changed:
            await session.commit()
            yield await end(
                SSEEventType.COMPLETE, {**done, "state": "unchanged", "change_set_id": None, "change_set_status": None}
            )
            return
        try:
            before = await _editable_preimages(session, project_id=plan.project_id, paths=list(changed))
            submission = await chokepoint.submit(
                session,
                MutationRequest(
                    project_id=plan.project_id,
                    items=tuple(_change_item_for(path, content, before) for path, content in changed.items()),
                    reason=_reason(plan, repair=body.repair),
                    origin="generation",
                    generation_run_id=run_id,
                    environment=body.environment,
                ),
                principal=principal,
            )
        except Exception as error:  # noqa: BLE001 - a refusal is the end of the stream, never its silence
            logger.warning("generation: run %s could not be submitted: %s", run_id, error)
            detail = getattr(getattr(error, "problem", None), "detail", None) or str(error)
            # The files are right and only their submission was refused, so the next run has nothing left to write.
            await session.rollback()
            stage = plan.stage if body.repair else "briefed"
            await update_plan(session, plan_id=plan.id, stage=stage, drafts=written, problem=detail)
            await session.commit()
            yield await end(
                SSEEventType.ERROR, {"state": "submission_refused", "detail": detail, "files": list(written)}
            )
            return
        yield await end(
            SSEEventType.COMPLETE,
            {
                **done,
                "state": "accepted",
                "change_set_id": str(submission.change_set_id) if submission.change_set_id else None,
                "change_set_status": submission.status,
                "outcome": submission.outcome,
            },
        )

    return respond(state, frames, work())


async def _remembered(request: Request, session: AsyncSession, project_id: uuid.UUID) -> str:
    """What this project's owner has preferred before, for the writer to respect."""
    port = getattr(request.app.state, "memory_port", None)
    if port is None:
        return ""
    memory = await port.memory_for_prompt(session, project_id=project_id)
    if memory.is_empty:
        return ""
    await port.record_injection(session, project_id=project_id, memory=memory)
    return f"## What this project's owner has preferred before\n\n{memory.content}"


def _reason(plan: PlanState, *, repair: bool) -> str:
    if repair:
        last = plan.history[-1]
        chosen = [str(i.get("title")) for i in last.get("ideas") or [] if i.get("id") in (last.get("chosen") or [])]
        return (f"change: {'; '.join(chosen)}" if chosen else f"repair: {last.get('cause', '')}")[:200]
    goal = next((line for line in (plan.brief or "").splitlines() if line.strip() and not line.startswith("#")), "")
    return f"written from the approved plan: {goal.strip()}"[:200]


async def _insert_run(
    session: AsyncSession, *, run_id: uuid.UUID, plan: PlanState, principal: Principal, service: GenerationService
) -> None:
    """Record the run as `running`. `served_from` is `pending` until something has actually served it."""
    await session.execute(
        text(
            "INSERT INTO generation_runs (id, project_id, tenant_id, requested_by, status, iterations_used, served_from, tier, "
            "prompt_tokens, completion_tokens, requested_endpoint_id, requested_model, plan_id) VALUES (:id, :project_id, :tenant_id, "
            ":requested_by, 'running', 0, 'pending', :tier, 0, 0, :requested_endpoint_id, :requested_model, :plan_id)"
        ),
        {
            "id": run_id,
            "project_id": plan.project_id,
            "tenant_id": principal.tenant_id,
            "requested_by": principal.user_id if principal.kind == "user" else None,
            "tier": service.attempted_tier[:32],
            # What was asked for, beside what will answer (`endpoint_id`, written at the end).
            "requested_endpoint_id": plan.endpoint_id,
            "requested_model": service.model_name,
            "plan_id": plan.id,
        },
    )
    await session.commit()


async def _finish_run(session: AsyncSession, *, run_id: uuid.UUID, outcome: GenerationOutcome) -> None:
    """Close the row with what happened: the attempts, the model that answered, the exact instruction, the advice."""
    await session.execute(
        text(
            "UPDATE generation_runs SET status = :status, prompt_tokens = :prompt_tokens, completion_tokens = :completion_tokens, "
            "served_from = :served_from, tier = :tier, endpoint_id = :endpoint_id, iterations_used = :iterations_used, "
            "attempts = CAST(:attempts AS jsonb), timings = CAST(:timings AS jsonb), rubric = CAST(:rubric AS jsonb), "
            "failure_reason = :failure_reason, compiled_prompt = COALESCE(:sent_prompt, compiled_prompt), finished_at = now() "
            "WHERE id = :id"
        ),
        {
            "id": run_id,
            "status": outcome.status,
            "prompt_tokens": outcome.prompt_tokens,
            "completion_tokens": outcome.completion_tokens,
            "served_from": outcome.served_from,
            "tier": outcome.tier[:32],
            "endpoint_id": outcome.endpoint_id,
            "iterations_used": outcome.iterations_used,
            "attempts": json.dumps(outcome.attempts),
            "timings": json.dumps(outcome.timings),
            "rubric": json.dumps({"notes": outcome.notes, "dropped": outcome.dropped, "reviewed": outcome.reviewed}),
            "failure_reason": outcome.failure_reason,
            "sent_prompt": outcome.sent_prompt,
        },
    )
    await session.commit()


async def _editable_preimages(session: AsyncSession, *, project_id: uuid.UUID, paths: Sequence[str]) -> dict[str, str]:
    """The indexed content of each path whose stored text is byte-identical to the file on disk.

    WHY THIS RETURNS FEWER PATHS THAN EXIST, AND WHY THAT IS THE POINT

    An `update` carries `old_content`, whose SHA-256 becomes `change_items.old_hash`, and the agent
    recomputes the hash of the file it is about to write and aborts the whole set if it disagrees. So a
    wrong pre-image does not corrupt anything — it makes the apply impossible. Getting it right is
    therefore not a nicety; it is the difference between an edit that can land and one that always
    refuses.

    `file_contents` stores REDACTED text (§6.3, §7.11), and `file_tree.content_hash` is the hash OF THE
    REDACTED TEXT — the agent redacts before it hashes. So the server holds no hash of the real file and
    cannot manufacture one. That is the correct design: unredacted content must not leave the machine.

    The consequence is precise rather than fatal. When a file had ZERO redactions the redactor returned
    its input unchanged, so the stored text and the bytes on disk are the same bytes, and hashing the
    stored text yields exactly what the agent will compute. When a file had one or more redactions the
    stored text differs from disk by construction, the true bytes are unknown here, and no `update` may
    be offered for it — the change set says so instead, and the file is created-or-refused rather than
    silently mangled.

    In practice the excluded set is small and its exclusion is honest: a Dockerfile or a manifest with a
    credential in it is a file whose readiness report already has something worse to say.
    """
    if not paths:
        return {}
    rows = (
        await session.execute(
            text(
                "SELECT f.path, c.content FROM file_contents c JOIN file_tree f ON f.id = c.file_id "
                "WHERE f.project_id = :p AND c.redaction_count = 0"
            ),
            {"p": project_id},
        )
    ).all()
    wanted = {path.replace("\\", "/").lower() for path in paths}
    return {
        str(row[0]).replace("\\", "/"): str(row[1]) for row in rows if str(row[0]).replace("\\", "/").lower() in wanted
    }


def _change_item_for(path: str, content: str, preimages: Mapping[str, str]) -> ChangeItemRequest:
    """An update when the pre-image is known, a create otherwise.

    THE CASE THIS FIXES. Every generated artifact used to be a `create`, and
    `agent/internal/executor/internal/mutate/apply.go` refuses a create whose target already exists —
    correctly, since a create asserts absence. So a project with a half-correct Dockerfile could be
    given a better one and could never apply it: the change set reached the agent, the agent refused the
    whole set with a conflict, and the change set ended `rolled_back`. That is the common case and the
    one where help is most valuable.

    An update carries the pre-image the agent verifies against, so the same change set now lands — and
    still refuses if the file moved on disk after compilation, which is the protection `old_hash` exists
    for and which a create could never express.
    """
    normalised = path.replace("\\", "/")
    existing = preimages.get(normalised)
    if existing is None:
        # Either the file does not exist, or its stored text is not the bytes on disk. Both mean no
        # honest pre-image is available, and a create is the only thing that can be claimed.
        return ChangeItemRequest(file_path=path, action="create", new_content=content)
    return ChangeItemRequest(
        file_path=path,
        action="update",
        old_content=existing,
        new_content=content,
    )


class GenerationRunResponse(BaseModel):
    """One generation run, including the exact instruction the model was given.

    WHY THE PROMPT BELONGS ON THE RECORD AND NOT ONLY IN A LOG. The row recorded the tier, the endpoint,
    the token counts, the retrieval record and the outcome — everything except what the model was asked
    to do. So when a run wrote a file to the wrong path there was no way to tell whether the model had
    disobeyed a correct instruction or obeyed a bad one, and those two faults have opposite fixes. The
    column was added with the compiler and nothing read it, which is the dead-column shape this codebase
    keeps producing; this route is the reader that makes it evidence rather than storage.

    `compiled_prompt` is None for a run made before the compiler existed, or for a request with no
    readiness findings behind it. That reads as "not recorded", which is true. An empty string would read
    as "the model was sent nothing", which is a different and false claim.
    """

    id: uuid.UUID
    project_id: uuid.UUID
    status: str
    tier: str | None = None
    endpoint_id: str | None = None
    served_from: str | None = None
    iterations_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    #: The exact text sent to the provider.
    compiled_prompt: str | None = None
    #: What the compiler estimated, beside the budget it was held to. Both are carried because a prompt
    #: that dropped a section is only explicable next to the limit that forced the drop.
    prompt_token_estimate: int | None = None
    prompt_token_budget: int | None = None
    #: The failing checks this run set out to fix, and the ones the budget could not hold. A user looking
    #: at an unchanged score needs to know a check was deferred rather than attempted and failed.
    addressed_checks: list[str] = Field(default_factory=list)
    deferred_checks: list[str] = Field(default_factory=list)
    #: Revision 0040: what was asked for, where the time went, and why a run failed.
    requested_endpoint_id: str | None = None
    requested_model: str | None = None
    timings: dict[str, float] = Field(default_factory=dict)
    failure_reason: str | None = None
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    #: The plan the run wrote files for, and the advice that did not stop it.
    plan_id: uuid.UUID | None = None
    #: The change set its files were submitted as, and where that stands.
    change_set_id: uuid.UUID | None = None
    change_set_status: str | None = None
    notes: list[dict[str, str]] = Field(default_factory=list)
    created_at: str | None = None
    finished_at: str | None = None


@router.get("/runs/{run_id}", summary="Read one generation run and the prompt it was given")
async def read_generation_run(
    run_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> GenerationRunResponse:
    """Return one run, including the instruction the model received.

    A MISSING RUN AND ANOTHER TENANT'S RUN ANSWER IDENTICALLY, with the same non-disclosing 403 the other
    read routes use. Distinguishing them would turn this into an enumeration oracle for run ids, exactly
    as it would for project ids.
    """
    row = (
        (
            await session.execute(
                text(
                    "SELECT id, project_id, tenant_id, status, tier, endpoint_id, served_from, "
                    "iterations_used, prompt_tokens, completion_tokens, compiled_prompt, "
                    "prompt_token_estimate, prompt_token_budget, addressed_checks, deferred_checks, "
                    "requested_endpoint_id, requested_model, timings, failure_reason, attempts, rubric, plan_id, "
                    "created_at, finished_at "
                    "FROM generation_runs WHERE id = :id"
                ),
                {"id": run_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None or row["tenant_id"] != principal.tenant_id:
        raise forbidden_problem()
    submitted = (
        await session.execute(
            text("SELECT id, status FROM change_sets WHERE generation_run_id = :id ORDER BY created_at DESC LIMIT 1"),
            {"id": run_id},
        )
    ).one_or_none()

    return GenerationRunResponse(
        change_set_id=submitted.id if submitted else None,
        change_set_status=str(submitted.status) if submitted else None,
        id=row["id"],
        project_id=row["project_id"],
        status=str(row["status"]),
        tier=row["tier"],
        endpoint_id=row["endpoint_id"],
        served_from=row["served_from"],
        iterations_used=int(row["iterations_used"] or 0),
        prompt_tokens=int(row["prompt_tokens"] or 0),
        completion_tokens=int(row["completion_tokens"] or 0),
        compiled_prompt=row["compiled_prompt"],
        prompt_token_estimate=row["prompt_token_estimate"],
        prompt_token_budget=row["prompt_token_budget"],
        # `or []` because a run with no addressed checks and a run made before the column existed are
        # both empty here, and neither is evidence about the other.
        addressed_checks=list(row["addressed_checks"] or []),
        deferred_checks=list(row["deferred_checks"] or []),
        requested_endpoint_id=row["requested_endpoint_id"],
        requested_model=row["requested_model"],
        timings=dict(row["timings"] or {}),
        failure_reason=row["failure_reason"],
        # Each attempt's verdict and duration, without any prompt text: the instruction is served once,
        # above, and nothing here can carry a header or credential.
        attempts=list(row["attempts"] or []),
        plan_id=row["plan_id"],
        notes=list((row["rubric"] or {}).get("notes") or []),
        created_at=row["created_at"].isoformat() if row["created_at"] else None,
        finished_at=row["finished_at"].isoformat() if row["finished_at"] else None,
    )


class GenerationModelChoice(BaseModel):
    """One model the Manual Generation page may offer. No credential or base URL is ever included."""

    endpoint_id: str | None
    provider: str
    model: str
    protocol: str | None = None
    available: bool
    reason: str | None = None
    default: bool = False


@router.get("/models", summary="The models a plan may be made with")
async def list_generation_models(request: Request) -> list[GenerationModelChoice]:
    """The automatic choice first, then each model that can be picked, with the reason when one cannot be called."""
    return [GenerationModelChoice(**choice) for choice in model_choices(request.app.state)]
