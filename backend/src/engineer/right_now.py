# SPDX-License-Identifier: Apache-2.0
"""What is going on at this moment, for an engineer who is asked about it.

It stands before everything else the engineer is told. A running deployment was once a line among two hundred, and the
answer to "is it getting deployed?" was that nothing was running.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.deployed import LEFT_SOMETHING
from ..core.feasibility import check_plan
from ..core.plan_store import PlanState
from ..core.project_source import project_source
from .website import the_website

_LOG_LINES: Final = 12
_ACTIVE: Final = frozenset({"pending", "running", "cancelling"})

#: What the product does and how. An answer about ForgeOps comes from here and is never made up.
HOW_IT_WORKS: Final = f"""## HOW FORGEOPS WORKS

- A project is a folder on the user's computer or a repository on GitHub. One from GitHub is copied to their computer and read by itself as soon as the agent is connected; before that the agent reports 0 files, and that is right.
- The agent is one program on the user's computer. It serves one project at a time, the one it was connected to last. `forgeops-agent run` goes on with that one, so it is never the way to connect another project. For that they need the whole command with a new code, and `connect_agent` shows it to them ready to copy: never tell them to run anything else, and never write a command with a made-up code. The window of the agent has to stay open while something is read, built or delivered.
- A deployment starts from the readiness score: the engineer asks, chooses the files, writes the prompt, writes the files. "Step by step" and "Automatic" are two ways through the same plan, and you can go both of them yourself with `deploy`. Automatic: you answer the questions from what they said, take the files, write the prompt and start the run, and it goes to the end by itself. Step by step: you do the same on the same page, show what you chose at each step, and go on when they say so. Without a word about it, it is automatic.
- An automatic deployment goes through G1 read the project, G2 write the files, G3 check that they fit together, G4 build, G5 deliver, G6 watch it come up, G7 look whether it really runs, and G8 repair, up to three times, whenever one of the others fails. Its page shows each of them, the log, and a button to stop or to try again.
- Values such as keys and passwords are kept in the Vault or as variables of an environment, sealed. The Vault calls the environments dev, test, staging and prod. The deployment takes them from there, or from the project's own .env file, which only the agent reads.
- What runs is under Deployments, with its address, its log, its costs, and buttons to restart, pause, go back and take down. A website on Vercel or Cloudflare Pages is there as well.
- For AWS nothing is made before the user has seen what it is and what it costs, and has said yes. When a first deployment fails for good, what it had made is taken down by itself.
- Before a deployment starts, ForgeOps checks whether it can work with what is connected, and refuses with the reason and another way when it cannot.
- What the user tells you to do becomes a job: they see its steps, a pointer shows each of them on its page, and they can pause or stop it. A job waits for slow things by itself and solves errors on the way. It goes on while a page of ForgeOps is open.
- What a user asks to be remembered is kept for the project. What repairs taught is under Lessons.

{the_website()}"""


def ago(when: datetime | None) -> str:
    if when is None:
        return "at an unknown time"
    seconds = int((datetime.now(UTC) - (when if when.tzinfo else when.replace(tzinfo=UTC))).total_seconds())
    if seconds < 60:
        return f"{max(seconds, 0)} seconds ago"
    return f"{seconds // 60} minutes ago" if seconds < 5400 else f"{seconds // 3600} hours ago"


def _so_far(began: datetime | None, ended: datetime | None = None) -> str:
    if began is None:
        return "not begun"
    seconds = int(((ended or datetime.now(UTC)) - began).total_seconds())
    return f"{seconds} seconds" if seconds < 90 else f"{seconds // 60} minutes"


async def right_now(session: AsyncSession, *, project_id: uuid.UUID, plan: PlanState | None) -> str:
    """The facts, in the order in which a person would tell them."""
    lines = [*await _the_run(session, project_id), *await _what_runs(session, project_id)]
    source = await project_source(session, project_id)
    if source is not None:
        lines.append(
            "- The agent on the user's computer is connected."
            if source.agent_connected
            else "- The agent on the user's computer is not connected at the moment. It is needed to read the project, to build, and for "
            "every deployment, also to Vercel, because a deployment begins with reading the project. It is NOT needed for the vault, "
            "for any page, or for a website that is online already."
        )
        if source.busy:
            lines.append(f"- {source.for_people()}")
    if plan is not None and plan.delivery:
        verdict = await check_plan(session, plan=plan)
        lines += [f"- WHAT IS WRONG WITH THE PLAN: {one.text()}" for one in verdict.obstacles if one.code != "no-agent"]
    waiting = await session.scalar(
        text("SELECT count(*) FROM change_sets WHERE project_id = :p AND status = 'pending_approval'"),
        {"p": project_id},
    )
    if waiting:
        lines.append(f"- {waiting} change{'s wait' if waiting > 1 else ' waits'} for a decision on the approvals page.")
    head = (
        "## RIGHT NOW\n\nLooked up this second. It is newer than anything in the conversation, so where the two disagree, this is "
        "right and what was said before is out of date."
    )
    return "\n".join([head, "", *lines])


async def _the_run(session: AsyncSession, project_id: uuid.UUID) -> list[str]:
    run = (
        (
            await session.execute(
                text(
                    "SELECT id, status, attempt_number, progress_pct, current_stage, error_summary, configuration, started_at, "
                    "completed_at, created_at FROM autonomous_deployments WHERE project_id = :p ORDER BY created_at DESC LIMIT 1"
                ),
                {"p": project_id},
            )
        )
        .mappings()
        .first()
    )
    if run is None:
        return ["- No automatic deployment has been started for this project."]
    page = f"/projects/{project_id}/autonomous-deploy/{run['id']}"
    stages = (
        (
            await session.execute(
                text(
                    "SELECT stage_name, status, started_at, completed_at, error_message FROM autonomous_deployment_stages "
                    "WHERE run_id = :r ORDER BY position"
                ),
                {"r": run["id"]},
            )
        )
        .mappings()
        .all()
    )
    names = [_stage_name(str(s["stage_name"]), run["configuration"]) for s in stages]
    if run["status"] not in _ACTIVE:
        went = _where_it_went(
            run["configuration"], [str(s["stage_name"]) for s in stages if s["status"] == "succeeded"]
        )
        said = {"succeeded": "succeeded", "failed": "FAILED", "cancelled": "was stopped by the user"}.get(
            str(run["status"]), str(run["status"])
        )
        why = f" The reason: {str(run['error_summary'])[:1200]}" if run["error_summary"] else ""
        return [
            f"- No deployment is running. The last one (attempt {run['attempt_number']}, page {page}) {said} "
            f"{ago(run['completed_at'] or run['created_at'])}, after {_so_far(run['started_at'], run['completed_at'])}.{went}{why}"
        ]
    at = next((i for i, s in enumerate(stages) if s["status"] == "running"), None)
    lines = [
        f"- A DEPLOYMENT IS RUNNING: attempt {run['attempt_number']}, for {_so_far(run['started_at'] or run['created_at'])}, page {page}."
        if run["status"] == "running"
        else f"- A deployment is {'being stopped' if run['status'] == 'cancelling' else 'about to start'}, page {page}."
    ]
    if at is not None:
        done = [names[i] for i in range(at)]
        lines.append(
            f"  It is at step {at + 1} of {len(stages)}, '{names[at]}', for {_so_far(stages[at]['started_at'])}."
            + (f" Done: {'; '.join(done)}." if done else "")
            + (f" Still to come: {'; '.join(names[at + 1 :])}." if at + 1 < len(names) else "")
        )
    logged = (
        await session.execute(
            text(
                "SELECT message, level, created_at FROM autonomous_deployment_logs WHERE run_id = :r ORDER BY log_seq DESC LIMIT :n"
            ),
            {"r": run["id"], "n": _LOG_LINES},
        )
    ).all()
    if logged:
        lines.append(f"  The last lines of its log, the newest one {ago(logged[0].created_at)}:")
        lines += [f"    {str(line.message)[:220]}" for line in reversed(logged)]
    lines.append(
        "  How long it takes: a first image build is usually 2 to 10 minutes, a container on this computer seconds after that, "
        "Vercel 1 to 3 minutes, a network with a load balancer and a database in AWS 10 to 20 minutes. Say what is left as an "
        "estimate, from the step it is at."
    )
    return lines


def _stage_name(name: str, configuration: Any) -> str:
    steps = configuration.get("plan_steps") if isinstance(configuration, Mapping) else None
    number = name.removeprefix("deliver_")
    if isinstance(steps, Sequence) and number.isdigit() and int(number) <= len(steps):
        return str(steps[int(number) - 1].get("title") or name)
    return {
        "G1_blueprint": "read the project",
        "G2_artifact": "write the files",
        "G3_consistency": "check that everything fits together",
        "github_release": "send it to GitHub",
        "vercel_deploy": "deploy it to Vercel",
        "G7_verification": "look at whether it really runs",
    }.get(name, name)


def _where_it_went(configuration: Any, done: Sequence[str]) -> str:
    """Where a finished run has put it, when the plan called that something else. Early plans said Cloudflare and used Vercel."""
    steps = configuration.get("plan_steps") if isinstance(configuration, Mapping) else None
    titles = [str(s.get("title")) for s in steps or [] if isinstance(s, Mapping) and s.get("kind") == "vercel"]
    if "vercel_deploy" not in done or not titles:
        return ""
    wrong = (
        " That was ForgeOps' mistake, and the user did not get the place they chose."
        if "vercel" not in titles[0].lower()
        else ""
    )
    return f" It put the website on VERCEL. The plan had called this step '{titles[0]}'.{wrong}"


async def _what_runs(session: AsyncSession, project_id: uuid.UUID) -> list[str]:
    rows = await session.execute(
        text(
            "SELECT DISTINCT ON (d.environment_id, d.delivery ->> 'kind', d.manifests ->> 0) d.id, e.name, d.status, "  # noqa: S608
            "d.delivery ->> 'title' AS title, d.delivery ->> 'kind' AS kind, d.report ->> 'address' AS address, d.report ->> 'phase' AS phase, "
            f"d.report -> 'estimate' ->> 'monthly' AS monthly, {LEFT_SOMETHING} AS there FROM deployments d "
            "JOIN environments e ON e.id = d.environment_id WHERE d.project_id = :p AND d.status <> 'discarded' "
            "AND d.delivery ->> 'forgotten' IS NULL "
            "ORDER BY d.environment_id, d.delivery ->> 'kind', d.manifests ->> 0, d.created_at DESC"
        ),
        {"p": project_id},
    )
    lines = []
    for row in rows.all():
        page = f"/projects/{project_id}/deployments/{row.id}"
        on = {"vercel": " on Vercel", "cloudflare": " on Cloudflare Pages", "opentofu": " in a cloud account"}.get(
            str(row.kind), " on this computer" if row.kind in {"docker", "compose"} else ""
        )
        what = f"'{row.title or 'a deployment'}' in {row.name}{on}"
        if row.there and row.status == "applied":
            cost = f", about ${float(row.monthly):.2f} a month" if row.monthly else ""
            lines.append(f"- RUNS: {what}{f' at {row.address}' if row.address else ''}{cost} ({page})")
        elif row.there:
            lines.append(
                f"- HALF THERE: {what} stopped in '{row.phase}'. What it had made still exists and may cost money ({page})"
            )
        elif row.status in {"planning", "planned", "applying", "pending_approval"}:
            waits = " and waits for the user's yes" if row.status in {"planned", "pending_approval"} else ""
            lines.append(f"- {what} is {row.status.replace('_', ' ')}{waits} ({page})")
    return lines or ["- Nothing of this project runs anywhere at the moment, as far as ForgeOps has delivered it."]
