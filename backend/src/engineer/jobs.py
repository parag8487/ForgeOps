# SPDX-License-Identifier: Apache-2.0
"""A job of the engineer: a goal, the steps to it, and how far it is.

The browser drives it. It asks "what now?", does what it is told with the user's own rights, says what came of it, and asks
again. Everything that has to be known for that is in the row, so a page that is loaded again goes on where it was.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.logging import redact_secrets
from ..core.places import BY_ID, places_named
from .catalogue import CATALOGUE, Draft, with_what_it_needs
from .catalogue import step as new_step
from .doing import Cannot, Ctx, Now, Show
from .solving import known_remedy

ENDED: Final = frozenset({"done", "stopped", "failed"})
#: How many errors are solved before it is said that it does not work.
MOST_ERRORS: Final = 5
#: How long a tab holds a job without asking what comes next. A closed tab lets go after that.
_HOLD_SECONDS: Final = 20
#: A job nobody has looked at for this long does not go on by itself when a page is opened again.
_LEFT_ALONE: Final = timedelta(minutes=30)
#: How long somebody may think about an error before it is asked about again.
_SOLVING_SECONDS: Final = 180
#: How often the same calls may be made in one step without anything having changed.
_MOST_ALIKE: Final = 3
_STOPPED: Final = "Stopped. What was done until then stays as it is."
_COLUMNS: Final = "id, tenant_id, user_id, project_id, goal, question, status, document, created_at, updated_at"


@dataclass(slots=True)
class Job:
    id: uuid.UUID
    tenant_id: uuid.UUID | None
    user_id: uuid.UUID | None
    project_id: uuid.UUID | None
    goal: str
    question: str
    status: str
    document: dict[str, Any]
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def steps(self) -> list[dict[str, Any]]:
        return self.document["steps"]  # type: ignore[no-any-return]

    @property
    def at(self) -> int:
        return int(self.document.get("at", 0))

    @property
    def step(self) -> dict[str, Any] | None:
        return self.steps[self.at] if self.at < len(self.steps) else None

    def end(self, status: str, said: str) -> None:
        self.status = status
        self.document["said"] = said


@dataclass(frozen=True, slots=True)
class Did:
    """What came of the calls the browser was told to make."""

    token: str
    ok: bool
    kept: Mapping[str, str] = field(default_factory=dict)
    code: str = ""
    status: int = 0
    detail: str = ""


# ─── the row ──────────────────────────────────────────────────────────────────


async def make_job(
    session: AsyncSession,
    draft: Draft,
    *,
    question: str,
    user_id: uuid.UUID | None,
    tenant_id: uuid.UUID | None,
    project_id: uuid.UUID | None,
) -> Job:
    """What the user asked for goes at once when nothing in it needs the one yes. Everything else waits for a press on Start."""
    steps = with_what_it_needs(draft.steps, await what_is_there(session, user_id, tenant_id, project_id))
    # What asks for its own press when its turn comes needs no Start before it.
    name = project_id and await session.scalar(text("SELECT name FROM projects WHERE id = :p"), {"p": project_id})
    at_once = draft.asked and all(one["care"] != "yes" for one in steps)
    job = Job(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        user_id=user_id,
        project_id=project_id,
        goal=draft.goal,
        question=redact_secrets(question)[:4000],
        status="running" if at_once else "proposed",
        document={"steps": steps, "at": 0, "errors": 0, "project_name": str(name or "")},
    )
    await session.execute(
        text(
            "INSERT INTO engineer_jobs (id, tenant_id, user_id, project_id, goal, question, status, document) VALUES "
            "(:id, :tenant, :user, :project, :goal, :question, :status, CAST(:document AS jsonb))"
        ),
        {
            "id": job.id,
            "tenant": tenant_id,
            "user": user_id,
            "project": project_id,
            "goal": job.goal,
            "question": job.question,
            "status": job.status,
            "document": json.dumps(job.document),
        },
    )
    # An offer nobody took up is out of date once there is another one.
    await session.execute(
        text(
            "UPDATE engineer_jobs SET status = 'stopped' WHERE user_id IS NOT DISTINCT FROM CAST(:u AS uuid) "
            "AND status = 'proposed' AND id <> :id"
        ),
        {"u": user_id, "id": job.id},
    )
    return job


async def what_is_there(
    session: AsyncSession, user_id: uuid.UUID | None, tenant_id: uuid.UUID | None, project_id: uuid.UUID | None
) -> set[str]:
    from .abilities.accounts import connected

    ctx = Ctx(session, user_id, tenant_id, project_id, {}, {})
    there = {one for one in ("github", "vercel", "cloudflare", "aws") if await connected(ctx, one)}
    if project_id is not None:
        there |= {"project"} | ({"agent"} if await ctx.agent_connected() else set())
    return there


def _job(row: Any) -> Job:
    data = dict(row)
    document = data["document"]
    data["document"] = json.loads(document) if isinstance(document, str) else dict(document)
    return Job(**data)


async def load_job(
    session: AsyncSession, job_id: uuid.UUID, *, user_id: uuid.UUID | None, lock: bool = False
) -> Job | None:
    """A job of this person. Nobody sees another one's."""
    row = (
        (
            await session.execute(
                text(
                    f"SELECT {_COLUMNS} FROM engineer_jobs WHERE id = :id AND user_id IS NOT DISTINCT FROM "  # noqa: S608
                    f"CAST(:u AS uuid){' FOR UPDATE' if lock else ''}"
                ),
                {"id": job_id, "u": user_id},
            )
        )
        .mappings()
        .first()
    )
    return _job(row) if row is not None else None


async def jobs_of(
    session: AsyncSession, *, user_id: uuid.UUID | None, active: bool = False, limit: int = 20
) -> list[Job]:
    """The newest first; with `active`, those that are not over, in the order in which they were asked for."""
    where = "status IN ('proposed', 'running', 'paused')" if active else "true"
    rows = await session.execute(
        text(
            f"SELECT {_COLUMNS} FROM engineer_jobs WHERE user_id IS NOT DISTINCT FROM CAST(:u AS uuid) AND {where} "  # noqa: S608
            f"ORDER BY created_at {'' if active else 'DESC'} LIMIT :n"
        ),
        {"u": user_id, "n": limit},
    )
    return [_job(row) for row in rows.mappings()]


async def save_job(session: AsyncSession, job: Job) -> None:
    await session.execute(
        text(
            "UPDATE engineer_jobs SET status = :status, project_id = (SELECT id FROM projects WHERE id = CAST(:project AS uuid)), "
            "document = CAST(:document AS jsonb), updated_at = now() WHERE id = :id"
        ),
        {"id": job.id, "status": job.status, "project": job.project_id, "document": json.dumps(job.document)},
    )


# ─── what comes next ──────────────────────────────────────────────────────────


async def go_on(session: AsyncSession, job: Job, *, by: str, word: str = "", did: Did | None = None) -> dict[str, Any]:
    """Takes in what was said and done, and answers with the job as it stands and what happens now."""
    if job.status not in ENDED and not _holds(job, by, taking=bool(word)):
        return shown(job, Now("wait", "Another tab is at it."), elsewhere=True)
    if word:
        _heard(job, word)
    elif job.status == "running" and job.updated_at and datetime.now(UTC) - job.updated_at > _LEFT_ALONE:
        job.status = "paused"
    if job.status in ENDED | {"proposed", "paused"}:
        return shown(job)
    if did is not None and (step := job.step) is not None and step.get("token") == did.token:
        step.pop("token", None)
        if did.ok:
            step["kept"].update({k: str(v)[:60_000] for k, v in did.kept.items() if k in step.get("expects", [])})
            step["kept"].pop("issued", None)
            step["kept"]["did"] = True
        elif (stands := _went_wrong(job, step, did.code or str(did.status), did.detail, did.status)) is not None:
            return shown(job, stands)
    return shown(job, await _next(session, job))


def _holds(job: Job, by: str, *, taking: bool) -> bool:
    """One tab does the work. Whoever presses a button has it from then on."""
    now, runner = datetime.now(UTC), job.document.get("runner") or {}
    if not taking and runner and runner.get("by") != by and datetime.fromisoformat(runner["until"]) > now:
        return False
    job.document["runner"] = {"by": by, "until": (now + timedelta(seconds=_HOLD_SECONDS)).isoformat()}
    return True


def _heard(job: Job, word: str) -> None:
    step = job.step
    if word == "stop":
        if step is not None and step["kept"].get("run_id") and not job.document.get("stopping"):
            # Whoever stops the job means the deployment as well.
            step["state"], step["say"] = "skipped", "Stopped."
            job.document["steps"] = [*job.steps[: job.at + 1], new_step("stop_deployment")]
            job.document["at"], job.document["stopping"], job.status = job.at + 1, True, "running"
            for flag in ("unsolved", "solving", "proposal"):
                job.document.pop(flag, None)
        elif job.status not in ENDED:
            job.end("stopped", _STOPPED)
    elif word == "pause":
        job.status = "paused" if job.status == "running" else job.status
    elif word in {"steps", "itself"}:
        # Which way it goes can be chosen until it begins. Afterwards "Do the rest by yourself" does the same.
        if job.status == "proposed":
            way = "step by step" if word == "steps" else "automatic"
            for one in job.steps:
                if one["do"] == "deploy":
                    one.update(new_step("deploy", one["args"] | {"mode": way}) | {"id": one["id"]})
    elif word in {"start", "resume"}:
        job.status = "running" if job.status in {"proposed", "paused"} else job.status
    elif word == "skip" and step is not None:
        step["state"], step["say"] = "skipped", "Left out."
        for flag in ("unsolved", "solving", "proposal"):
            job.document.pop(flag, None)
        _forward(job)
    elif step is not None and (proposal := job.document.pop("proposal", None)) is not None:
        change_steps(job, proposal["steps"], proposal["say"])
    elif step is not None and (key := step.pop("asking", None)):
        step["kept"].setdefault("words", {})[key] = word


def _forward(job: Job) -> None:
    if job.step is not None:
        job.step.pop("asking", None)
    job.document["at"] = job.at + 1


async def _next(session: AsyncSession, job: Job) -> Now | None:
    if job.document.get("unsolved"):
        return Now("wait", "I am looking for the cause.", key="" if being_solved(job) else "solve")
    if (proposal := job.document.get("proposal")) is not None:
        return _proposed(proposal)
    while (step := job.step) is not None:
        ability, kept = CATALOGUE[step["do"]], step["kept"]
        if step["state"] == "todo":
            step["state"] = "doing"
            step["began"] = str(await session.scalar(text("SELECT now()")))
        if step["care"] == "alone" and (kept.get("words") or {}).get("care") != "yes":
            step["asking"] = "care"
            step["offered"] = [["yes", step["label"]], ["skip", "Leave it out"], ["stop", "Stop"]]
            question = f"{step['label']}? {ability.means}".strip()
            return Now(
                "ask",
                question,
                choices=(("yes", step["label"]), ("skip", "Leave it out"), ("stop", "Stop")),
                key="care",
            )
        if (until := kept.get("wait_until")) and datetime.fromisoformat(until) > datetime.now(UTC):
            return Now("wait", str(step.get("say") or "I try it again in a moment."))
        ctx = Ctx(
            session,
            job.user_id,
            job.tenant_id,
            job.project_id,
            step["args"],
            kept,
            step["began"],
            str(job.id),
            step["id"],
            said=job.question,
        )
        try:
            now = await ability.run(ctx)
            if now.kind == "do":
                _not_in_circles(step, now)
        except Cannot as reason:
            if (stands := _went_wrong(job, step, reason.code, reason.detail)) is not None:
                return stands
            continue
        if project := kept.get("project"):
            job.project_id = uuid.UUID(str(project))
        step["say"] = now.say
        if now.kind == "done":
            step["state"] = "done"
            if now.link:
                step["link"] = {"path": now.link[0], "label": now.link[1]}
            _forward(job)
            # A page that was asked for is shown, also when nothing else had to be done.
            if now.show is not None:
                job.document["show"] = now.show.path
            continue
        if now.kind == "do":
            step["token"], kept["issued"] = uuid.uuid4().hex[:8], True
            step["expects"] = [name for call in now.calls for name in call.keep.values()]
        elif now.kind == "ask":
            step["asking"] = now.key
            step["offered"] = [list(one) for one in now.choices]
            if puzzled := kept.pop("puzzled", ""):
                now = replace(now, say=f"I am not sure what you mean by '{puzzled}'. {now.say}")
        return now
    if job.document.get("stopping"):
        job.end("stopped", _STOPPED)
        return None
    said = next((s["say"] for s in reversed(job.steps) if s["state"] == "done"), "Done.")
    job.end("done", said)
    return None


def _not_in_circles(step: dict[str, Any], now: Now) -> None:
    """The same calls, made again and again without an error and without anything changing, are an error too."""
    alike = json.dumps([call.as_json() for call in now.calls], sort_keys=True, default=str)[:500]
    seen = step["kept"].setdefault("calls", {})
    seen[alike] = seen.get(alike, 0) + 1
    if seen[alike] > _MOST_ALIKE:
        seen.clear()
        raise Cannot("no-progress", f"'{now.say}' was done {_MOST_ALIKE} times, and nothing changed.")


# ─── what goes wrong ──────────────────────────────────────────────────────────


def _went_wrong(job: Job, step: dict[str, Any], code: str, detail: str, status: int = 0) -> Now | None:
    """Puts it right when it is known how, and returns None. Otherwise what has to happen first."""
    detail = redact_secrets(detail)[:4000] or "It did not work, and no reason was given."
    step["kept"].pop("issued", None)
    if code == "stopped":
        step["state"], step["say"] = "failed", detail
        job.end("stopped", detail)
        return None
    remedy = known_remedy(step, code, detail, status)
    step["tries"].append({"code": code, "error": detail, "remedy": remedy.name if remedy else "thinking"})
    if remedy is not None and remedy.name == "wait":
        step["say"] = remedy.say
        step["kept"]["wait_until"] = (datetime.now(UTC) + timedelta(seconds=remedy.seconds)).isoformat()
        return Now("wait", remedy.say)
    if remedy is not None and remedy.name == "again":
        return None
    if remedy is not None and remedy.name == "before":
        step["state"] = "todo"
        job.steps[job.at : job.at] = [dict(one) for one in remedy.steps]
        return None
    if remedy is not None and remedy.name == "ask":
        step["asking"] = "after"
        show = Show(remedy.page) if remedy.page else None
        return Now("ask", remedy.say, show, choices=(("yes", "It is done, go on"), ("stop", "Stop")), key="after")
    if remedy is not None or job.document.get("errors", 0) >= MOST_ERRORS:
        step["state"], step["say"] = "failed", detail
        job.end(
            "failed", remedy.say if remedy else f"I have tried {MOST_ERRORS} ways, and it still does not work: {detail}"
        )
        return None
    step["say"] = detail
    job.document["errors"] = job.document.get("errors", 0) + 1
    job.document["unsolved"] = True
    return Now("wait", "That did not work. I am looking for the cause.", key="solve")


def being_solved(job: Job) -> bool:
    """Whether somebody is thinking about it right now. Asking twice would cost twice."""
    since = job.document.get("solving")
    return bool(since) and datetime.now(UTC) - datetime.fromisoformat(since) < timedelta(seconds=_SOLVING_SECONDS)


def _proposed(proposal: Mapping[str, Any]) -> Now:
    listed = "; ".join(one["label"] for one in proposal["steps"])
    return Now(
        "ask",
        f"{proposal['say']} I would now: {listed}. That is more than you agreed to. Shall I?",
        choices=(("yes", "Do it like this"), ("stop", "Stop")),
        key="proposal",
    )


def _the_same_work(new: Mapping[str, Any], failed: Mapping[str, Any]) -> bool:
    """Whether a step does what the failed one did. Only a plan that is asked for anew is thrown away: to plan a project a
    second time because its build failed costs minutes, and arrives at the same build."""
    if new["do"] != failed["do"]:
        return False
    if new["do"] != "deploy":
        return bool(new["args"] == failed["args"])
    one, other = new["args"], failed["args"]
    return (
        one.get("plan") != "new"
        and not one.get("wish")
        and one.get("environment", "") == other.get("environment", "")
        and places_named(one.get("where", ""))[0] == places_named(other.get("where", ""))[0]
    )


def change_steps(job: Job, steps: Sequence[dict[str, Any]], say: str) -> None:
    """The steps from here on are replaced. What failed stays in the list, with what became of it."""
    failed = job.step
    if failed is None:
        return
    rest = [dict(one) for one in steps]
    if rest and _the_same_work(rest[0], failed):
        # The same thing once more, after something about it was put right: it keeps its plan and what the user answered.
        kept = {
            k: v
            for k, v in failed["kept"].items()
            if k in {"plan_id", "words", "row", "filled", "done_steps", "results"}
        }
        rest[0]["kept"] = kept | {"attempt": int(failed["kept"].get("attempt", 0)) + 1}
        rest[0]["tries"] = failed["tries"]
    failed["state"], failed["say"] = "changed", say
    failed.pop("asking", None)
    job.document["steps"] = [*job.steps[: job.at + 1], *rest]
    job.document["at"] = job.at + 1


# ─── as the page reads it ─────────────────────────────────────────────────────


def understood(job: Job) -> dict[str, Any] | None:
    """What a deployment was understood to be, so that a mistake is seen before anything is done. None for any other job."""
    deploy = next((one for one in reversed(job.steps) if one["do"] == "deploy"), None)
    if deploy is None:
        return None
    args = deploy["args"]
    came = next((one for one in reversed(job.steps) if one["do"] in {"add_project", "use_project"}), None)
    source = came["args"] if came is not None else {}
    where = places_named(args.get("where", ""))[0]
    return {
        "from_github": source.get("repository", ""),
        "project": source.get("project", "") or ("" if came else job.document.get("project_name", "")),
        "folder": source.get("folder", ""),
        "places": [{"id": one, "name": BY_ID[one].label.split(",")[0]} for one in where],
        "repository": args.get("repository", "") if "github" in where else "",
        "visibility": args.get("visibility") or "private",
        "way": "steps" if args.get("mode", "").lower().startswith("step") else "itself",
    }


def shown(job: Job, now: Now | None = None, *, elsewhere: bool = False) -> dict[str, Any]:
    step = job.step
    instruction: dict[str, Any] | None = None
    if now is not None and job.status == "running":
        solve = now.kind == "wait" and now.key == "solve"
        instruction = {
            "kind": "solve" if solve else now.kind,
            "say": now.say,
            "path": now.show.path if now.show else "",
            "spots": [spot.as_json() for spot in now.show.spots] if now.show else [],
            "calls": [call.as_json() for call in now.calls],
            "choices": [{"word": word, "label": label} for word, label in now.choices],
            "many": now.many,
            "pair": dict(now.pair) if now.pair else None,
            "token": step.get("token", "") if step and now.kind == "do" else "",
        }
    return {
        "id": str(job.id),
        "goal": job.goal,
        "status": job.status,
        "project_id": str(job.project_id) if job.project_id else None,
        "at": job.at,
        "said": job.document.get("said", ""),
        "show": job.document.get("show", ""),
        "elsewhere": elsewhere,
        "understood": understood(job),
        "now": instruction,
        "steps": [
            {
                "id": one["id"],
                "label": one["label"],
                "care": one["care"],
                "state": one["state"],
                "say": one["say"],
                "because": one.get("because", ""),
                "link": one.get("link"),
                "solved": [t["error"][:300] for t in one["tries"]] if one["state"] in {"done", "doing"} else [],
            }
            for one in job.steps
        ],
        "created_at": job.created_at.isoformat() if job.created_at else None,
    }


async def job_lines(session: AsyncSession, *, user_id: uuid.UUID | None) -> list[str]:
    """For the engineer, who has to know what it is doing itself."""
    lines = []
    for job in await jobs_of(session, user_id=user_id, active=True, limit=3):
        step = job.step
        where = f", at step {job.at + 1} of {len(job.steps)}: {step['label']}. {step['say']}" if step else ""
        state = {"proposed": "waits for the user to press Start", "paused": "is paused"}.get(
            job.status, "is being done by you"
        )
        lines.append(f"- YOUR OWN JOB '{job.goal}' {state}{where}")
    # What became of the last one, also when an older one is still waiting.
    ended = next((job for job in await jobs_of(session, user_id=user_id, limit=8) if job.status in ENDED), None)
    if ended is not None and ended.updated_at and datetime.now(UTC) - ended.updated_at < timedelta(hours=1):
        said = str(ended.document.get("said", ""))[:600]
        lines.append(f"- Your last job, '{ended.goal}', is {ended.status}: {said}")
    return lines
