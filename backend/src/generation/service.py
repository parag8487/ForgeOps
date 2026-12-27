# SPDX-License-Identifier: Apache-2.0
"""Writes the files a plan approved: write, check, review, correct.

Every file comes from the model, from the approved prompt and the whole project. There is nothing to fall back to. A run
that cannot produce a file that passes says which file and why, and keeps the ones that were right for the next attempt.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

from pydantic import BaseModel, Field

from ..core.aws_module import HOW_IT_IS_DONE, goes_to_aws
from ..core.hcl import OPENTOFU, one_setting_a_line
from ..core.lessons import NOTHING, Taught
from ..core.model_port import ArtifactModelPort, ModelCompletion, plain_reason, waiting_in_words
from ..core.node_facts import above_every_prompt
from ..core.plan_contract import DeliveryStep, PlannedFile
from ..core.project_dossier import ProjectDossier
from ..core.readiness_findings import CHECK_EXPLANATIONS
from ..core.score_change import score_change
from ..core.sse import SSEEventType, format_event
from ..core.structured_output import ask_structured, complete_when_available
from ..secrets.redaction import create_redacted_prompt
from .gate import Finding, check_files, put_right
from .models import MAX_GENERATION_ITERATIONS
from .writing import split_files, writing_instruction

logger = logging.getLogger(__name__)

#: How much of the project travels with one instruction. About 60,000 tokens.
DEFAULT_BUDGET_CHARS: Final = 240_000
#: The files have passed every check by the time they are reviewed, so nobody waits longer than this for a second opinion.
REVIEW_SECONDS: Final = 90.0


@dataclass(frozen=True, slots=True)
class GeneratedFile:
    """One file, ready to become a `change_items` row."""

    path: str
    content: str


@dataclass(frozen=True, slots=True)
class WritingOrder:
    """Everything one run is given."""

    #: The prompt the user approved.
    brief: str
    #: Exactly the files to write, and nothing else.
    files: tuple[PlannedFile, ...]
    dossier: ProjectDossier
    delivery: tuple[DeliveryStep, ...] = ()
    #: Files an earlier run already got right.
    drafts: Mapping[str, str] = field(default_factory=dict)
    #: What is known to be wrong before the first attempt, and the version it is wrong with. Used by a repair.
    complaints: Mapping[str, Sequence[str]] = field(default_factory=dict)
    previous: Mapping[str, str] = field(default_factory=dict)
    #: Anything else the writer has to know, such as the failure being repaired.
    situation: str = ""
    #: What earlier deployments taught. Its rules send a file back once and never stop it.
    taught: Taught = NOTHING

    @property
    def around(self) -> str:
        """What ForgeOps does with these files, where they have to be written for exactly that."""
        told = [HOW_IT_IS_DONE] if any(goes_to_aws(step) for step in self.delivery) else []
        written = [file.path for file in self.files]
        told += (
            [facts] if (facts := above_every_prompt(self.dossier.bodies, self.dossier.locks, written=written)) else []
        )
        built = [
            f"- {path} is built from the folder '{step.settings.context}'. Every source of its COPY lines is written from there: "
            f"`COPY package.json ./` and never `COPY {step.settings.context}/package.json ./`. Its .dockerignore belongs into that folder."
            for step in self.delivery
            if step.kind == "docker" and (step.settings.context or ".").strip("./")
            for path in step.files
            if path.rsplit("/", 1)[-1].lower().startswith("dockerfile") or path.lower().endswith(".dockerfile")
        ]
        return "\n\n".join([*told, *(["# WHERE THE IMAGES ARE BUILT\n\n" + "\n".join(built)] if built else [])])


@dataclass(slots=True)
class GenerationOutcome:
    """What a run produced, filled in while it streams so the caller can store it afterwards."""

    run_id: uuid.UUID
    files: list[GeneratedFile] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    validation_passed: bool = False
    status: str = "running"
    served_from: str = "pending"
    tier: str = ""
    endpoint_id: str | None = None
    iterations_used: int = 0
    #: One record per attempt: how long it took, what became of it and why.
    attempts: list[dict[str, Any]] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    failure_reason: str | None = None
    #: The exact redacted text of the first instruction.
    sent_prompt: str | None = None
    #: Files that passed although the run as a whole did not.
    drafts: dict[str, str] = field(default_factory=dict)
    #: Advice that did not stop anything, shown to the user beside the files.
    notes: list[dict[str, str]] = field(default_factory=list)
    #: Files the model wrote although nobody asked for them.
    dropped: list[str] = field(default_factory=list)
    reviewed: bool = False


class References(Protocol):
    """Looks up the versions a file names. `generation/references.ReferenceChecker` in production."""

    async def check(self, files: dict[str, str]) -> list[Finding]: ...

    async def corrected(self, files: dict[str, str]) -> dict[str, str]: ...


class ReviewFinding(BaseModel):
    path: str
    problem: str = Field(max_length=600, description="What goes wrong, and when.")
    quote: str = Field(
        default="", max_length=400, description="The line it is about, copied exactly. Empty when something is missing."
    )
    must_fix: bool


class Review(BaseModel):
    findings: list[ReviewFinding] = Field(max_length=20)


Emit = Callable[[SSEEventType, dict[str, Any]], None]


def _given_up(files: Mapping[str, str], order: WritingOrder) -> dict[str, list[str]]:
    """What protects the deployment today and is gone in its correction. Many an error goes away with its safeguard."""
    if not order.situation.strip():
        return {}
    paths, bodies = order.dossier.paths, order.dossier.bodies
    return {
        path: [
            f"it no longer has {known.looked_for}, which the file it corrects has. Repair the cause in a way that keeps it"
            for check, _, _ in score_change({path: body}, paths=paths, bodies=bodies).lost
            if (known := CHECK_EXPLANATIONS.get(check))
        ]
        for path, body in files.items()
        if path in paths
    }


class GenerationService:
    """Streams one run. The caller emits the terminal event, because only it knows whether the files could be submitted."""

    def __init__(
        self,
        *,
        model: ArtifactModelPort,
        max_attempts: int = MAX_GENERATION_ITERATIONS,
        budget_chars: int = DEFAULT_BUDGET_CHARS,
        references: References | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not 1 <= max_attempts <= MAX_GENERATION_ITERATIONS:
            # The same bound is a CHECK on `generation_runs.iterations_used`.
            raise ValueError(f"max_attempts must be between 1 and {MAX_GENERATION_ITERATIONS}, got {max_attempts}")
        self._model = model
        self._max_attempts = max_attempts
        self._budget = budget_chars
        self._references = references
        self._sleep = sleep

    @property
    def attempted_tier(self) -> str:
        return self._model.tier_name

    @property
    def model_name(self) -> str | None:
        return getattr(self._model, "model_name", None)

    async def write(self, order: WritingOrder, *, outcome: GenerationOutcome) -> AsyncGenerator[str]:
        """Yield `status`, `progress`, `token` and `validation` frames, and leave the result on `outcome`."""
        run = {"run_id": str(outcome.run_id)}
        outcome.tier = self.attempted_tier
        paths = [f.path for f in order.files]
        yield format_event(SSEEventType.STATUS, {**run, "state": "running", "files": paths})

        current = {p: b for p, b in order.drafts.items() if p in paths and p not in order.complaints}
        previous = {**order.previous, **{p: b for p, b in order.drafts.items() if p in order.complaints}}
        complaints: dict[str, list[str]] = {p: list(c) for p, c in order.complaints.items() if p in paths}
        raised: set[tuple[str, str]] = set()
        #: Everything that was wrong with a file so far. The next correction must not bring back an earlier mistake.
        refused: dict[str, list[str]] = {}
        blocking: dict[str, list[str]] = {}
        if all(p in current for p in paths):
            # Everything was written and accepted before, and only what came after it failed. The project may have
            # changed since, so the files are checked again; they are not thought about again.
            blocking, _ = await self._judge(current, order)
            complaints = {p: list(found) for p, found in blocking.items()}
            outcome.reviewed = not complaints

        for attempt in range(1, self._max_attempts + 1):
            wanted = [p for p in paths if p not in current or p in complaints]
            if wanted:
                yield format_event(
                    SSEEventType.PROGRESS,
                    {
                        **run,
                        "state": "writing",
                        "attempt": attempt,
                        "max_attempts": self._max_attempts,
                        "files": wanted,
                        "model": self.model_name,
                    },
                )
                instruction = writing_instruction(
                    brief=order.brief,
                    files=order.files,
                    wanted=wanted,
                    dossier=order.dossier,
                    budget=self._budget,
                    done=current,
                    complaints=complaints,
                    earlier={p: [m for m in found if m not in complaints.get(p, ())] for p, found in refused.items()},
                    previous={**previous, **{p: current[p] for p in wanted if p in current}},
                    situation=order.situation,
                    around=order.around,
                )
                for p, found in complaints.items():
                    refused[p] = list(dict.fromkeys([*refused.get(p, ()), *found]))
                if outcome.sent_prompt is None:
                    outcome.sent_prompt = str(create_redacted_prompt(instruction))
                started = time.monotonic()
                answered: list[ModelCompletion] = []
                async for frame in _stream(
                    lambda emit, i=instruction, w=wanted, a=attempt: self._ask(i, set(w), a, run, emit), answered
                ):  # type: ignore[misc]
                    yield frame
                result = answered[0]
                seconds = round(time.monotonic() - started, 3)
                outcome.timings[f"attempt_{attempt}_model_seconds"] = seconds
                outcome.timings["model_seconds"] = round(outcome.timings.get("model_seconds", 0.0) + seconds, 3)
                outcome.iterations_used = attempt
                self._count(result, outcome)
                if not result.ok or not result.content:
                    outcome.failure_reason = plain_reason("; ".join(result.failure_reasons))
                    outcome.attempts += [_attempt(attempt, seconds, "no_answer", outcome.failure_reason, wanted)]
                    break
                written, cut = split_files(result.content)
                # What is wrong with the form only is put right here. Asking again would cost minutes and a request.
                written = {p: one_setting_a_line(b) if p.endswith(OPENTOFU) else b for p, b in written.items()}
                written = await self._at_real_versions(written)
                outcome.dropped = sorted({*outcome.dropped, *(set(written) - set(paths))})
                candidate = {**current, **{p: written[p] for p in wanted if p in written}}
                candidate, slips = put_right(candidate, dossier=order.dossier, delivery=order.delivery)
                outcome.notes += slips
                missing = {
                    p: [
                        "your answer was cut off by the output limit before this file ended; write it shorter"
                        if p == cut
                        else "you did not write this file"
                    ]
                    for p in wanted
                    if p not in written
                }
                yield format_event(SSEEventType.PROGRESS, {**run, "state": "checking", "attempt": attempt})
                blocking, advice = await self._judge(candidate, order)
                # A correction that broke a file that worked is worse than the file it corrected.
                reverted = [
                    p for p in wanted if p in current and blocking.get(p) and p in written and current[p] != written[p]
                ]
                if reverted:
                    _, before = await self._judge({**candidate, **{p: current[p] for p in reverted}}, order)
                    kept = {**candidate, **{p: current[p] for p in reverted}}
                    after, _ = await self._judge(kept, order)
                    if not any(after.get(p) for p in reverted):
                        candidate, blocking, advice = kept, after, before
                        outcome.notes += [{"path": p, "message": m} for p in reverted for m in complaints.get(p, [])]
                    else:
                        reverted = []  # the earlier version does not work either, so the new one is what is corrected
                current = candidate
                fresh = {p: [m for m in found if (p, m) not in raised] for p, found in advice.items()}
                raised |= {(p, m) for p, found in advice.items() for m in found}
                complaints = {
                    p: [
                        *blocking.get(p, []),
                        # Advice about something the user decided against is not a reason to put it back.
                        *(f"{m} (Skip this where the prompt decided otherwise.)" for m in fresh.get(p, [])),
                        *missing.get(p, []),
                    ]
                    for p in paths
                    if p not in (reverted or ()) and (blocking.get(p) or fresh.get(p) or missing.get(p))
                }
                previous = dict(current)
                stopped = {
                    p: [*blocking.get(p, []), *missing.get(p, [])] for p in paths if blocking.get(p) or missing.get(p)
                }
                blocking = stopped
                yield format_event(
                    SSEEventType.VALIDATION,
                    {
                        **run,
                        "attempt": attempt,
                        "passed": not stopped,
                        "findings": [f"{p}: {m}" for p, found in stopped.items() for m in found],
                        "advice": [f"{p}: {m}" for p, found in advice.items() for m in found],
                        "dropped": outcome.dropped,
                    },
                )
                outcome.attempts += [
                    _attempt(
                        attempt,
                        seconds,
                        "refused" if stopped else "passed",
                        "; ".join(f"{p}: {m}" for p, f in stopped.items() for m in f),
                        wanted,
                    )
                ]
                if complaints and attempt < self._max_attempts:
                    continue
                if stopped:
                    break
                outcome.notes += [
                    {"path": p, "message": m} for p, found in advice.items() for m in found if p not in reverted
                ]

            if outcome.reviewed or attempt == self._max_attempts:
                break
            yield format_event(SSEEventType.PROGRESS, {**run, "state": "reviewing", "attempt": attempt})
            reviews: list[Review | None] = []
            async for frame in _stream(
                lambda emit, c=dict(current): self._review(c, order, run, emit, outcome), reviews
            ):  # type: ignore[misc]
                yield frame
            review = reviews[0]
            if review is None:
                break
            outcome.reviewed = True
            complaints = {}
            for finding in review.findings:
                body = current.get(finding.path)
                if body is None or (finding.quote.strip() and _squeeze(finding.quote) not in _squeeze(body)):
                    continue  # a remark about a line that is not there
                if finding.must_fix:
                    complaints.setdefault(finding.path, []).append(
                        finding.problem + (f' (at "{finding.quote.strip()}")' if finding.quote.strip() else "")
                    )
                else:
                    outcome.notes += [{"path": finding.path, "message": finding.problem}]
            if not complaints:
                break
            yield format_event(
                SSEEventType.VALIDATION,
                {
                    **run,
                    "attempt": attempt,
                    "passed": True,
                    "findings": [],
                    "advice": [f"{p}: {m}" for p, f in complaints.items() for m in f],
                    "reviewer": True,
                },
            )

        complete = all(p in current for p in paths)
        if complete and not blocking and outcome.failure_reason is None:
            outcome.files = [GeneratedFile(p, current[p]) for p in paths]
            outcome.validation_passed = True
            outcome.status = "accepted"
        else:
            outcome.status = "failed"
            outcome.drafts = {p: b for p, b in current.items() if p not in blocking}
            outcome.failure_reason = outcome.failure_reason or "These files could not be made to work: " + "; ".join(
                f"{p} ({'; '.join(found)})" for p, found in blocking.items()
            )
        unique = {(n["path"], n["message"]): n for n in outcome.notes}
        outcome.notes = list(unique.values())

    # ── the two questions put to the model ────────────────────────────────────

    async def _ask(
        self, instruction: str, wanted: set[str], attempt: int, run: dict[str, str], emit: Emit
    ) -> ModelCompletion:
        shown = _Shown(wanted)

        async def on_token(text: str) -> None:
            for path, piece in shown.feed(text):
                emit(SSEEventType.TOKEN, {**run, "path": path, "text": piece, "attempt": attempt})

        async def on_thought(text: str) -> None:
            emit(SSEEventType.PROGRESS, {**run, "state": "thinking", "text": text})

        async def on_wait(seconds: float, reasons: str) -> None:
            told = {"wait_seconds": round(seconds), "said": waiting_in_words(seconds, reasons)}
            emit(SSEEventType.PROGRESS, {**run, "state": "provider_busy_retrying", **told})

        result = await complete_when_available(
            self._model,
            instruction,
            sleep=self._sleep,
            on_wait=on_wait,
            on_token=on_token,
            on_thought=on_thought,
            may_serve_from_cache=False,
            store_in_cache=False,
        )
        if result.ok and result.content and not shown.started:
            # Answered in one piece, by a provider that does not stream.
            await on_token(result.content + "\n")
        return result

    async def _review(
        self, files: dict[str, str], order: WritingOrder, run: dict[str, str], emit: Emit, outcome: GenerationOutcome
    ) -> Review | None:
        """A second pair of eyes on files that passed every check. None when the reviewer could not be asked."""

        async def on_thought(text: str) -> None:
            emit(SSEEventType.PROGRESS, {**run, "state": "thinking", "text": text})

        shown = "\n\n".join(f"### {path}\n{body.rstrip()}" for path, body in files.items())
        instruction = (
            "You are a senior DevOps engineer reviewing a colleague's files before they go to production. The prompt they worked "
            "from, their files and the whole project follow.\n\n"
            "Go through what happens when these files are used, step by step: what is in the build context, what each stage has, "
            "which user runs what and what it may write to, what starts before what, whether each command and tool exists in the "
            "image it runs in, whether a health check can succeed, what happens on the first start with an empty database, and on "
            "a restart. Check that everything the prompt asks for is there, and that nothing it excludes is.\n\n"
            "Report only what you can point at. `quote` is the line, copied exactly, or empty when something is missing. "
            "`must_fix` is for what would break the deployment, lose data, expose something, or contradict the prompt. Taste is "
            "not a finding. An empty list is a good answer when the files are right.\n\n"
            f"{order.around}\n\n# THE PROMPT\n\n{order.brief}\n\n{order.situation}\n\n# THE FILES\n\n{shown}\n\n"
        )
        with contextlib.suppress(Exception):
            async with asyncio.timeout(REVIEW_SECONDS):
                answer = await ask_structured(
                    self._model,
                    instruction=instruction
                    + order.dossier.render(budget_chars=max(self._budget - len(instruction), 20_000)),
                    schema=Review,
                    attempts=2,
                    on_thought=on_thought,
                    sleep=self._sleep,
                )
            outcome.prompt_tokens += answer.usage.get("prompt_tokens", 0)
            outcome.completion_tokens += answer.usage.get("completion_tokens", 0)
            return answer.value
        return None

    # ── judging ───────────────────────────────────────────────────────────────

    async def _at_real_versions(self, files: dict[str, str]) -> dict[str, str]:
        if self._references is None:
            return files
        try:
            return await self._references.corrected(files)
        except Exception:  # a lookup that fails changes nothing
            logger.warning("generation: versions could not be corrected", exc_info=True)
            return files

    async def _judge(
        self, files: dict[str, str], order: WritingOrder
    ) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        findings = check_files(files, dossier=order.dossier, delivery=order.delivery)
        if self._references is not None:
            try:
                findings += await self._references.check(files)
            except Exception:  # a lookup that fails proves nothing about the file
                logger.warning("generation: versions could not be looked up", exc_info=True)
        blocking: dict[str, list[str]] = {}
        advice: dict[str, list[str]] = {}
        for finding in findings:
            (blocking if finding.blocking else advice).setdefault(finding.path, []).append(finding.message)
        for path, message in order.taught.complaints(files):
            advice.setdefault(path, []).append(message)
        for path, given_up in _given_up(files, order).items():
            advice[path] = [*advice.get(path, []), *given_up]
        return blocking, advice

    @staticmethod
    def _count(result: ModelCompletion, outcome: GenerationOutcome) -> None:
        usage = result.usage or {}
        outcome.prompt_tokens += usage.get("prompt_tokens", 0)
        outcome.completion_tokens += usage.get("completion_tokens", 0)
        outcome.endpoint_id = result.endpoint_id or outcome.endpoint_id
        if result.ok:
            outcome.served_from = result.served_from or "provider"


def _attempt(number: int, seconds: float, verdict: str, reason: str, files: Sequence[str]) -> dict[str, Any]:
    return {"attempt": number, "seconds": seconds, "verdict": verdict, "reason": reason[:2000], "files": list(files)}


def _squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text)


async def _stream[T](start: Callable[[Emit], Awaitable[T]], into: list[T]) -> AsyncGenerator[str]:
    """Run `start`, yielding what it emits as it emits it, and leave its result in `into`."""
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def work() -> T:
        try:
            return await start(lambda event, data: queue.put_nowait(format_event(event, data)))
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(work())
    try:
        while (frame := await queue.get()) is not None:
            yield frame
        into.append(await task)
    finally:
        # Closing the stream stops the call it is paying for.
        if not task.done():
            task.cancel()


class _Shown:
    """Turns the raw answer into pieces of named files, so a page shows files and not markers."""

    _MARKER = re.compile(r"^\s*<<<(?:FILE:?\s+(?P<path>.+?)|END(?: FILE)?)\s*>>>\s*$")

    def __init__(self, wanted: set[str]) -> None:
        self._wanted = wanted
        self._path: str | None = None
        self._line = ""
        self.started = False

    def feed(self, text: str) -> list[tuple[str, str]]:
        self.started = True
        pieces: list[tuple[str, str]] = []
        self._line += text
        while "\n" in self._line:
            line, self._line = self._line.split("\n", 1)
            if marker := self._MARKER.match(line):
                path = marker.group("path")
                self._path = path.strip("`'\"").removeprefix("./") if path else None
            elif self._path in self._wanted:
                pieces.append((self._path, line + "\n"))
        return pieces
