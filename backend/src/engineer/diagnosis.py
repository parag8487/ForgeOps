# SPDX-License-Identifier: Apache-2.0
"""What went wrong, from the exact output of the failure and not from a retelling of it.

The server reads the error itself. A browser that assembles a description of the problem sends what it happened to be
showing, and a diagnosis of a summary is a guess.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Final, Literal

from pydantic import BaseModel, Field, ValidationInfo, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.incident_port import Conclusion
from ..core.lessons import Kept, Lesson, kind_of, tried_on, worth_keeping
from ..core.plan_contract import Evidence, path_problem
from ..core.project_dossier import ProjectDossier
from ..core.repair_text import attempts_text, repair_situation
from ..core.silent_agent import silence_in
from ..secrets.redaction import redact_source

logger = logging.getLogger(__name__)

__all__ = [
    "Diagnosis",
    "Failure",
    "as_conclusion",
    "attempts_text",
    "diagnosis_problems",
    "failure_from_report",
    "load_automatic_failure",
    "load_deployment_failure",
    "load_incident_failure",
    "repair_situation",
]

#: The end of a log holds the reason, so that is what is kept of a long one.
MAX_ERROR_CHARS: Final = 40_000
_HEAD_CHARS: Final = 4_000


@dataclass(frozen=True, slots=True)
class Failure:
    phase: str
    text: str
    files: list[str] = field(default_factory=list)
    source: dict[str, str] = field(default_factory=dict)


#: A quote shows where to look. A longer one is cut, because a right diagnosis is worth more than its form.
MAX_QUOTE_CHARS: Final = 400


class Change(BaseModel):
    path: str = Field(max_length=400)
    why: str = Field(
        min_length=5,
        max_length=1200,
        description="What has to change in this file, exactly, and why that fixes the cause.",
    )


class Diagnosis(BaseModel):
    what_happened: str = Field(max_length=600, description="In plain words, for somebody who does not read logs.")
    cause: str = Field(max_length=900, description="The root cause, not the last symptom.")
    log_quote: str = Field(
        max_length=MAX_QUOTE_CHARS, description="One or two lines of the error output that show it, copied exactly."
    )
    evidence: list[Evidence] = Field(default_factory=list, max_length=6)
    sure: Literal["certain", "likely", "guess"]
    changes: list[Change] = Field(default_factory=list, max_length=8)
    user_must: list[str] = Field(
        default_factory=list, max_length=8, description="What only the user can do, step by step."
    )
    lesson: Lesson = Field(
        default_factory=Lesson,
        description="What this teaches about every other project of this kind. Leave its fields empty when the cause is "
        "particular to this project, or outside its files.",
    )
    misled_by: str = Field(
        default="",
        description="When following one of WHAT EARLIER DEPLOYMENTS TAUGHT caused this failure, that sentence, copied. "
        "Otherwise empty.",
    )

    @field_validator("log_quote", mode="before")
    @classmethod
    def _short(cls, quote: Any) -> Any:
        return quote.strip()[:MAX_QUOTE_CHARS] if isinstance(quote, str) else quote

    @field_validator("what_happened", "cause", mode="before")
    @classmethod
    def _bounded_text(cls, said: Any, info: ValidationInfo) -> Any:
        most = 600 if info.field_name == "what_happened" else 900
        return said if not isinstance(said, str) or len(said) <= most else said[: most - 1].rstrip() + "…"


#: What lies outside the project's files, and therefore with the user.
_OUTSIDE: Final = re.compile(
    r"docker|account|sign in|log ?in|credential|password|token|permission|quota|billing|domain|dns|network|install|start|"
    r"connect|upgrade|disk|memory",
    re.I,
)


def without_own_work(value: Diagnosis) -> Diagnosis:
    """The same diagnosis, and nothing on the user's list that its own changes do."""
    changed = {name for change in value.changes for name in (change.path, change.path.rsplit("/", 1)[-1])}
    theirs = [step for step in value.user_must if not any(name in step for name in changed)]
    if len(theirs) < len(value.user_must):  # the list was misunderstood, so only what cannot be in a file is believed
        theirs = [step for step in theirs if _OUTSIDE.search(step)]
    return value.model_copy(update={"user_must": theirs})


#: Where the agent has not come to the project's files yet. What it says there is the whole story.
_BEFORE_THE_FILES: Final = frozenset({"docker", "tool", "account", "infrastructure state"})


def known_cause(failure: Failure) -> Diagnosis | None:
    """The diagnosis of a failure nobody has to think about, because ForgeOps saw what happened."""
    if failure.phase in _BEFORE_THE_FILES:
        said = failure.text.split("\n\n", 1)[0].strip()
        return Diagnosis(
            what_happened=said[:600],
            cause="It stopped before it came to your files, so they are not the cause.",
            log_quote=said[:400],
            sure="certain",
            user_must=["Put that right on the computer or in the account, and run the step again."],
        )
    if (said := silence_in(failure.text)) is None:
        return None
    return Diagnosis(
        what_happened="The agent on your computer went away while it was working, so nobody knows how far it came.",
        cause="It was closed or restarted, the computer went to sleep, or its connection broke. Your files are not the cause.",
        log_quote=said,
        sure="certain",
        user_must=[
            "Start the agent again on that computer, with `forgeops-agent run`.",
            "Run the step again. ForgeOps looks at what is there already and goes on from it.",
        ],
    )


def lesson_to_keep(value: Diagnosis, *, dossier: ProjectDossier, to_aws: bool) -> dict[str, Any]:
    """What this diagnosis teaches, ready to be stored once a deployment has shown that it is right.

    `lesson_kept` is that, or None, and then `lesson_left_out` says what it was and why, so that nobody has to wonder. A
    diagnosis is worth having without a lesson, so nothing that goes wrong here reaches it.
    """
    try:
        kept = _lesson_of(value, dossier=dossier, to_aws=to_aws)
    except Exception:  # noqa: BLE001 - see above
        logger.warning("lessons: what a diagnosis teaches could not be read", exc_info=True)
        return {"lesson_kept": None, "lesson_left_out": None}
    if isinstance(kept, Kept):
        return {"lesson_kept": asdict(kept), "lesson_left_out": None}
    left_out = {**value.lesson.model_dump(), "why": kept} if value.lesson.rule.strip() else None
    return {"lesson_kept": None, "lesson_left_out": left_out}


def _lesson_of(value: Diagnosis, *, dossier: ProjectDossier, to_aws: bool) -> Kept | str:
    if value.sure == "guess" or not value.changes or value.user_must:
        return "it is a guess, or something only the user can do is part of it"
    kept = worth_keeping(value.lesson, quote=value.log_quote, dossier=dossier, to_aws=to_aws)
    if isinstance(kept, str):
        return kept
    wrong = {change.path: dossier.bodies.get(change.path) or "" for change in value.changes}
    return tried_on(kept, [body for path, body in wrong.items() if body and kind_of(path, body) == kept.file_kind])


def as_conclusion(value: Diagnosis, failure: Failure) -> Conclusion | None:
    """The diagnosis the way an incident keeps it. None for a guess, which is not a cause."""
    if value.sure == "guess":
        return None
    where = [c.path for c in value.changes] or [e.path for e in value.evidence] or [failure.phase]
    remedy = [f"{c.path}: {c.why}" for c in value.changes] or value.user_must
    return Conclusion(problem=value.cause, location=", ".join(dict.fromkeys(where)), fix="\n".join(remedy))


def _bounded(output: str) -> str:
    cleaned = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", output).replace("\r\n", "\n")
    cleaned = redact_source(cleaned)[0]
    if len(cleaned) <= MAX_ERROR_CHARS:
        return cleaned
    return f"{cleaned[:_HEAD_CHARS]}\n[... {len(cleaned) - MAX_ERROR_CHARS} characters left out ...]\n{cleaned[-(MAX_ERROR_CHARS - _HEAD_CHARS) :]}"


def failure_from_report(
    report: Mapping[str, Any], *, files: Sequence[str], source: dict[str, str] | None = None
) -> Failure:
    """Everything the agent reported about a failure, in the order a person would read it."""
    parts: list[str] = []
    if command := report.get("invocation") or report.get("command"):
        parts.append(f"Command: {command}")
    if error := report.get("error"):
        parts.append(str(error))
    wrong = [w for w in report.get("workloads") or [] if isinstance(w, Mapping) and not w.get("ready")]
    if wrong:
        parts.append("Not running as it should:\n" + "\n".join(f"{w.get('name')}: {w.get('detail')}" for w in wrong))
    if output := report.get("output"):
        parts.append(f"Output:\n{output if isinstance(output, str) else json.dumps(output, indent=1)}")
    logs = report.get("logs")
    if isinstance(logs, Mapping):
        parts += [f"Log of {name}:\n{body}" for name, body in logs.items() if str(body).strip()]
    # Agents before 0.2 put the container log into the list of what was applied. For infrastructure it is a yes or a no.
    applied = report.get("applied")
    parts += [str(a) for a in (applied if isinstance(applied, list) else []) if "logs:" in str(a)[:40]]
    return Failure(
        phase=str(report.get("phase") or "deployment"),
        text=_bounded("\n\n".join(parts) or "The agent reported a failure and gave no detail."),
        files=[str(f) for f in report.get("files") or files],
        source=source or {},
    )


async def load_deployment_failure(
    session: AsyncSession, *, deployment_id: uuid.UUID, project_id: uuid.UUID
) -> tuple[Failure, uuid.UUID | None] | None:
    """A deployment's own failure and the plan it belongs to. None when it did not fail."""
    row = (
        (
            await session.execute(
                text("SELECT status, report, manifests, plan_id FROM deployments WHERE id = :id AND project_id = :p"),
                {"id": deployment_id, "p": project_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None or row["status"] not in {"failed", "degraded"}:
        return None
    report = row["report"] if isinstance(row["report"], Mapping) else {}
    return failure_from_report(
        report, files=list(row["manifests"] or []), source={"deployment_id": str(deployment_id)}
    ), row["plan_id"]


async def load_automatic_failure(
    session: AsyncSession, *, run_id: uuid.UUID, project_id: uuid.UUID
) -> tuple[Failure, uuid.UUID | None] | None:
    """The failed stage of an automatic run, with that stage's whole log."""
    run = (
        (
            await session.execute(
                text(
                    "SELECT primary_error, configuration FROM autonomous_deployments WHERE id = :id AND project_id = :p"
                ),
                {"id": run_id, "p": project_id},
            )
        )
        .mappings()
        .first()
    )
    if run is None or not run["primary_error"]:
        return None
    error = dict(run["primary_error"])
    details = error.get("details") if isinstance(error.get("details"), Mapping) else {}
    lines = (
        await session.execute(
            text(
                "SELECT message FROM autonomous_deployment_logs WHERE run_id = :id AND stage_name = :s ORDER BY log_seq"
            ),
            {"id": run_id, "s": error.get("stage_name")},
        )
    ).scalars()
    # What an earlier attempt printed was answered by a repair already, and would only lead astray.
    newest: list[str] = []
    for line in lines:
        newest = [] if str(line).startswith("Repaired. Trying again:") else [*newest, str(line)]
    report = {
        **details,
        "phase": error.get("stage_name"),
        "error": error.get("message"),
        "output": "\n".join(newest),
    }
    configuration = run["configuration"] or {}
    plan_id = configuration.get("plan_id") if isinstance(configuration, Mapping) else None
    return failure_from_report(report, files=[], source={"autonomous_run_id": str(run_id)}), uuid.UUID(
        plan_id
    ) if plan_id else None


async def load_incident_failure(
    session: AsyncSession, *, incident_id: uuid.UUID, project_id: uuid.UUID
) -> tuple[Failure, uuid.UUID | None] | None:
    """An incident as a failure to diagnose: what was observed, and the deployment's own error if there is one."""
    incident = (
        (
            await session.execute(
                text(
                    "SELECT title, source, occurrences, origin_kind, origin_id, detail FROM incidents "
                    "WHERE id = :id AND project_id = :p"
                ),
                {"id": incident_id, "p": project_id},
            )
        )
        .mappings()
        .first()
    )
    if incident is None:
        return None
    parts = [
        f"{incident['title']} (seen {incident['occurrences']} time(s), reported by {incident['source']})",
        f"Observed:\n{json.dumps(incident['detail'] or {}, indent=1, default=str)}",
    ]
    earlier = (
        (
            await session.execute(
                text(
                    "SELECT problem, location, fix FROM incident_analyses WHERE incident_id = :id AND state = 'analysed' "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"id": incident_id},
            )
        )
        .mappings()
        .first()
    )
    if earlier is not None:
        parts.append(f"An earlier look said: {earlier['problem']} Where: {earlier['location']} Idea: {earlier['fix']}")

    files, plan_id, phase = [], None, str(incident["origin_kind"] or incident["source"])
    about = {"incident_id": str(incident_id)}
    if incident["origin_kind"] == "deployment":
        with contextlib.suppress(ValueError):
            origin = uuid.UUID(str(incident["origin_id"]))
            if found := await load_deployment_failure(session, deployment_id=origin, project_id=project_id):
                report, plan_id = found
                files, phase, about = report.files, report.phase, about | report.source
                parts.insert(1, report.text)
    return Failure(phase=phase, text=_bounded("\n\n".join(parts)), files=files, source=about), plan_id


#: What a tool writes before each line: `[docker] #12 42.98 `, or the time.
_BEFORE_A_LINE: Final = re.compile(r"^\s*(?:\[docker\]\s*)?(?:#\d+\s+)?(?:\d+\.\d+\s+)?")
_MARKS_THE_CAUSE: Final = re.compile(
    r"\berror\b|\bfail|\bfatal\b|\bdenied\b|\bnot found\b|exception|refused|cannot", re.I
)


def _bare(line: str) -> str:
    return re.sub(r"\s+", "", _BEFORE_A_LINE.sub("", line))


def real_quote(quote: str, log: str) -> str | None:
    """The quote as it stands in the log. A model leaves out the numbers before a line, or joins two lines, and is right all
    the same. None when not one line of it is there."""
    if quote.strip() and re.sub(r"\s+", "", quote) in re.sub(r"\s+", "", log):
        return quote
    lines = [(line, _bare(line)) for line in log.splitlines()]
    kept = []
    for part in re.split(r"\n|\\n|\s\.{3}\s|…", quote):
        if len(bare := _bare(part)) >= 12 and (found := next((line for line, b in lines if bare in b), None)):
            kept.append(_BEFORE_A_LINE.sub("", found).strip())
    return "\n".join(dict.fromkeys(kept))[:MAX_QUOTE_CHARS] or None


def with_a_real_quote(value: Diagnosis, failure: Failure) -> Diagnosis:
    """The diagnosis with words that are in the log: its own when they are, and otherwise the line that names an error."""
    if (quote := real_quote(value.log_quote, failure.text)) is not None:
        return value if quote == value.log_quote else value.model_copy(update={"log_quote": quote})
    lines = [_BEFORE_A_LINE.sub("", line).strip() for line in failure.text.splitlines()]
    marked = [line for line in lines if _MARKS_THE_CAUSE.search(line)] or [line for line in lines if line] or [""]
    sure = "likely" if value.sure == "certain" else value.sure
    return value.model_copy(update={"log_quote": marked[-1][:MAX_QUOTE_CHARS], "sure": sure})


def only_the_quote_is_wrong(value: Diagnosis, failure: Failure, dossier: ProjectDossier) -> bool:
    """Whether everything that somebody acts on is right. Then it is used, whatever became of the quote."""
    return not diagnosis_problems(with_a_real_quote(value, failure), failure, dossier)


def diagnosis_problems(value: Diagnosis, failure: Failure, dossier: ProjectDossier) -> list[str]:
    problems = []
    if real_quote(value.log_quote, failure.text) is None:
        problems.append(
            "`log_quote` is not in the error output; copy the words that show the cause exactly as they are there"
        )
    if not value.changes and not value.user_must:
        problems.append(
            "there is neither a change to a file nor anything for the user to do, so nobody can act on this"
        )
    for change in value.changes:
        if (reason := path_problem(change.path)) is not None:
            problems.append(f"'{change.path}' cannot be written: {reason}")
        current = dossier.by_path.get(change.path)
        if current is not None and current.redacted:
            problems.append(
                f"'{change.path}' cannot be rewritten: it holds a secret that was removed before you saw it"
            )
    return problems
