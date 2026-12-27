# SPDX-License-Identifier: Apache-2.0
"""Carrying out a plan without a person watching: writing its files, delivering its steps, and repairing what fails.

Every step here is a call to the endpoint a person would have used on the page. That is what makes automatic mode the
same deployment, and it is why nothing in this module decides what a file contains or how it is delivered.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from ..core.deployed import LEFT_SOMETHING
from .autonomous_service import (
    DELIVERY_STAGE_PREFIX,
    STAGE_GITHUB_RELEASE,
    STAGE_VERCEL_DEPLOY,
    AutonomousDeploymentService,
    plan_steps,
    runs_by_itself,
)
from .build_log import reason_in
from .infrastructure import in_words
from .plan_client import PlanClient

if TYPE_CHECKING:
    from .autonomous_models import AutonomousDeployment

logger = logging.getLogger(__name__)

#: How often one and the same error is repaired before a person has to look.
MAX_REPAIRS: Final = 3
#: The most repairs of a step, when each of them brings it to another error. That is progress, and worth going on.
MAX_REPAIRS_IN_ALL: Final = 6
#: A delivery that has not ended by then is reported as such. Longer than the agent's own limit for one.
_DELIVERY_SECONDS: Final = 60 * 60
#: How long a deployment waits for somebody's yes.
_APPROVAL_SECONDS: Final = 60 * 60
#: A deployment in one of these has not ended. In the second kind it is a person's turn.
_WORKING: Final = frozenset({"planning", "applying"})
_WAITING: Final = frozenset({"planned", "pending_approval"})
#: What stopped it there is no file's fault: a login that has expired, Docker that is not running, a value nobody gave.
_FOR_THE_USER: Final = frozenset({"account", "configuration", "docker", "plan", "tool"})
_PROGRESS_CHANNEL: Final = "forgeops:sse:command:{command_id}"

#: What an unplanned run asks for, by the target its strategy names.
_WISHES: Final = {
    "agent": "Run it with Docker on the computer where the project lives.",
    "github": "Commit the deployment files to the project's GitHub repository.",
    "vercel": "Deploy it to Vercel.",
}


def _ctx(context: Any, key: str) -> Any:
    return context.get(key) if isinstance(context, dict) else getattr(context, key, None)


@dataclass(slots=True)
class Engineer:
    """The engineer's API as the run's owner sees it, and the governance that approves what it writes."""

    client: PlanClient
    chokepoint: Any


@asynccontextmanager
async def engineer(
    session: AsyncSession, run: AutonomousDeployment, context: Any = None, *, stage: str
) -> AsyncIterator[Engineer]:
    """The same routes the browser calls, in this process, so automatic mode cannot come to decide anything differently."""
    from ..auth.models import UserRole
    from ..auth.principal import Principal
    from .worker_app import create_worker_asgi_client, get_or_create_worker_app

    app, http, owned = _ctx(context, "app"), _ctx(context, "client"), None
    if http is None:
        app = app or await get_or_create_worker_app()
        owner = Principal.for_user(
            user_id=run.created_by,
            subject=f"user:{run.created_by}",
            email="autonomous-deploy@forgeops.internal",
            role=UserRole.DEVELOPER,
            tenant_id=await _tenant(session, run.project_id),
        )
        http = owned = create_worker_asgi_client(app, owner)

    async def say(line: str) -> None:
        await log(session, run, context, stage, line)

    pulse = getattr(_ctx(context, "_pipeline_heartbeat"), "pulse", None)
    chokepoint = _ctx(context, "chokepoint") or getattr(getattr(app, "state", None), "governance_chokepoint", None)
    try:
        yield Engineer(PlanClient(http, pulse=pulse, say=say), chokepoint)
    finally:
        if owned is not None:
            await owned.aclose()


async def log(
    session: AsyncSession, run: AutonomousDeployment, context: Any, stage: str, line: str, level: str = "INFO"
) -> None:
    """One line in the run's log, shown at once. A log line that cannot be written must not end the run."""
    with contextlib.suppress(Exception):
        await AutonomousDeploymentService().append_logs(
            session,
            run_id=run.id,
            stage_name=stage,
            entries=[(line, level)],
            fence_token=getattr(run, "fence_token", None),
        )
        await session.commit()
        redis, publisher = _ctx(context, "redis"), _ctx(context, "outbox_publisher")
        if redis is not None and publisher is not None:
            await publisher.drain_run_events(session, redis, run.id)


async def stored_variables(session: AsyncSession, run: AutonomousDeployment, context: Any = None) -> dict[str, str]:
    """What ForgeOps holds for this run's environment, for a platform that runs the application itself."""
    from .worker_app import get_or_create_worker_app

    environment = (
        await session.execute(
            text(
                "SELECT name FROM environments WHERE project_id = :p AND id = coalesce(CAST(:e AS uuid), id) "
                "ORDER BY position LIMIT 1"
            ),
            {"p": run.project_id, "e": (run.configuration or {}).get("environment_id")},
        )
    ).scalar_one_or_none()
    if environment is None:
        return {}
    app = _ctx(context, "app") or await get_or_create_worker_app()
    return dict(await app.state.deployment_variables(session, project_id=run.project_id, environment_name=environment))


async def _tenant(session: AsyncSession, project_id: uuid.UUID) -> uuid.UUID | None:
    return (
        await session.execute(text("SELECT tenant_id FROM projects WHERE id = :p"), {"p": project_id})
    ).scalar_one_or_none()


# ─── files ────────────────────────────────────────────────────────────────────


async def write_planned_files(
    session: AsyncSession,
    run: AutonomousDeployment,
    *,
    workspace_path: Path,
    context: Any = None,
    repair: bool = False,
    stage: str = "G2_artifact",
) -> list[str]:
    """Write the files of this run's plan, approve them in its owner's name, and wait until they are in the project.

    A run started without a plan gets one here, made of the engineer's own recommendations.
    """
    from .autonomous_governance import approve_and_materialize_generation_change_set

    configuration = dict(run.configuration or {})
    async with engineer(session, run, context, stage=stage) as helper:
        if configuration.get("plan_id"):
            plan = await helper.client.read(configuration["plan_id"])
        else:
            plan = await helper.client.decide_everything(
                run.project_id,
                wish=_wish(run),
                endpoint_id=configuration.get("endpoint_id"),
                lessons=configuration.get("lessons", True),
            )
            configuration.update(plan_id=plan["id"], plan_steps=plan["delivery"])
            run.configuration = configuration
            flag_modified(run, "configuration")
            await session.commit()
        wanted = [f["path"] for f in plan["files"] if f["include"]]
        if not wanted or (not repair and await _in_place(session, run, plan, wanted)):
            return []
        written = await helper.client.write(plan["id"], repair=repair)
        if written.change_set_id is None:
            return written.files
        if helper.chokepoint is None:
            raise RuntimeError("governance is not composed in this process, so the files cannot be approved")
        await approve_and_materialize_generation_change_set(
            session,
            chokepoint=helper.chokepoint,
            change_set_id=written.change_set_id,
            generation_run_id=written.run_id,
            run_id=run.id,
            project_id=run.project_id,
            tenant_id=await _tenant(session, run.project_id),
            initiating_user_id=run.created_by,
            # The user's own folder is the agent's to write. A folder this server cannot read is not made up here.
            workspace_dir=workspace_path if workspace_path.is_dir() else None,
            allowed_files=written.files,
            needs_agent=any(runs_by_itself(s) and s.get("kind") not in {"github", "vercel"} for s in plan["delivery"]),
            say=lambda line: log(session, run, context, stage, line, "WARN"),
            alive=getattr(_ctx(context, "_pipeline_heartbeat"), "pulse", None),
        )
        return written.files


async def _in_place(session: AsyncSession, run: AutonomousDeployment, plan: dict[str, Any], wanted: list[str]) -> bool:
    """Whether the plan's files were written and approved before this run, so nobody pays for them twice."""
    if plan.get("stage") != "generated" or not plan.get("generation_run_id"):
        return False
    applied = (
        await session.execute(
            text(
                "SELECT status = 'applied' FROM change_sets WHERE generation_run_id = :g ORDER BY created_at DESC LIMIT 1"
            ),
            {"g": plan["generation_run_id"]},
        )
    ).scalar_one_or_none()
    known = (
        await session.execute(
            text("SELECT count(*) FROM file_tree WHERE project_id = :p AND path = ANY(:w)"),
            {"p": run.project_id, "w": wanted},
        )
    ).scalar_one()
    # No change set means that every file was already in the project exactly as written.
    return applied is not False and int(known) == len(wanted)


def _wish(run: AutonomousDeployment) -> str:
    """What somebody who started a run without a plan has said by starting it."""
    from .autonomous_gates import _active_targets_for_strategy

    targets = _active_targets_for_strategy(str(getattr(run.strategy, "value", run.strategy)))
    said = ["This deployment runs without anybody watching.", *(w for t, w in _WISHES.items() if t in targets)]
    return " ".join(said)


# ─── delivery ─────────────────────────────────────────────────────────────────


async def evaluate_delivery(session: AsyncSession, run: AutonomousDeployment, context: Any = None) -> Any:
    """Deliver one step of the plan through the paired agent, the way the deploy button does, and wait for its verdict."""
    from .autonomous_gates import GateResult, _is_simulation_mode

    stage = str(_ctx(context, "stage_name") or f"{DELIVERY_STAGE_PREFIX}1")
    index = int(stage.removeprefix(DELIVERY_STAGE_PREFIX)) - 1
    steps = plan_steps(run)
    step = steps[index] if index < len(steps) else {"kind": "docker", "title": "The delivery"}
    title = str(step.get("title") or step.get("kind"))
    if _is_simulation_mode(session, run, context):
        return GateResult(
            gate_id="",
            passed=True,
            status="succeeded",
            message=f"[SIMULATION] {title}: nothing was delivered",
            details={"simulated": True, "kind": step.get("kind")},
        )

    configuration = dict(run.configuration or {})
    async with engineer(session, run, context, stage=stage) as helper:
        environment_id = configuration.get("environment_id") or await helper.client.environment(run.project_id)
        started = await helper.client.deploy(
            run.project_id, environment_id=environment_id, plan_id=configuration["plan_id"], step=index
        )
        deployment = await _follow(session, run, context, stage, helper.client, started)

    report = dict(deployment.get("report") or {})
    details = {
        **{k: v for k, v in report.items() if k not in {"file_digests"}},
        "deployment_id": deployment["id"],
        "kind": step.get("kind"),
        "live": True,
        "url": report.get("address"),
        "user_must": deployment["status"] in _WAITING | {"discarded"} or report.get("phase") in _FOR_THE_USER,
    }
    if deployment.get("healthy") is True:
        where = (
            report.get("address")
            or ", ".join(str(w.get("name")) for w in report.get("workloads") or [])
            or report.get("directory")
            or "delivered"
        )
        return GateResult(gate_id="", passed=True, status="succeeded", message=f"{title}: {where}", details=details)
    ended = str(deployment.get("status"))
    turned_down = "it was turned down among the approvals, so nothing was delivered" if ended == "discarded" else None
    reason = report.get("error") or turned_down or report.get("output") or f"the deployment ended as {ended}"
    return GateResult(
        gate_id="", passed=False, status="failed", message=f"{title}: {str(reason)[:1500]}", details=details
    )


async def _follow(
    session: AsyncSession,
    run: AutonomousDeployment,
    context: Any,
    stage: str,
    client: PlanClient,
    started: dict[str, Any],
    *,
    patient: bool = True,
) -> dict[str, Any]:
    """Watch a deployment until it has ended, passing the agent's output on to the run's log as it arrives.

    `patient` waits for a person's yes. Without it, one that needs a yes is handed back as it is."""
    deployment, seen, since, told = started["deployment"], "", time.monotonic(), False
    # Often at first, because a container that was built before is up in a second or two.
    pause = 0.4
    redis = _ctx(context, "redis")
    pubsub = None
    try:
        while True:
            deployment = await client.deployment(run.project_id, deployment["id"])
            status = str(deployment["status"])
            waiting, passed = status in _WAITING, time.monotonic() - since
            if status not in _WORKING | _WAITING:
                return deployment
            if status != seen:
                # Working a plan out and carrying it out are two commands, and each has a channel of its own.
                seen, since, passed = status, time.monotonic(), 0.0
                if redis is not None and not waiting:
                    await _leave(pubsub)
                    pubsub = await _subscribe(session, redis, deployment)
            if passed > (_APPROVAL_SECONDS if waiting else _DELIVERY_SECONDS):
                return {**deployment, "report": {**(deployment.get("report") or {}), "error": _too_late(status)}}
            if waiting and not patient and passed > 5:
                return deployment
            if waiting and not told and (status != "planned" or passed > 1.5):  # one that needs nobody goes on at once
                told = True
                await log(session, run, context, stage, _asks_for(deployment, started), "WARN")
            pause = min(pause * 1.5, 3.0)
            lines = await _new_lines(pubsub, seconds=pause) if pubsub is not None else []
            if lines:
                with contextlib.suppress(Exception):
                    await AutonomousDeploymentService().append_logs(
                        session,
                        run_id=run.id,
                        stage_name=stage,
                        entries=lines,
                        fence_token=getattr(run, "fence_token", None),
                    )
                    await session.commit()
                    if (publisher := _ctx(context, "outbox_publisher")) is not None:
                        await publisher.drain_run_events(session, redis, run.id)
            elif pubsub is None:
                await asyncio.sleep(pause)
    finally:
        await _leave(pubsub)


def _asks_for(deployment: dict[str, Any], started: dict[str, Any]) -> str:
    """What somebody has to look at before it goes on."""
    if deployment["status"] == "planned":
        said = in_words(deployment.get("report") or {}, deployment.get("delivery"))
        return f"It is worked out: {said}. Nothing is created or changed until you say yes to it."
    return (
        f"Waiting for your confirmation. The environment {started.get('environment') or ''} asks for one before "
        "anything is delivered."
    )


def _too_late(status: str) -> str:
    if status == "planned":
        return (
            "Nobody said yes to the plan within an hour. It is still there for a day: say yes to it on the deployment's "
            "page, or start again."
        )
    if status == "pending_approval":
        return "nobody approved this step in time"
    return "the agent did not report an end in time"


async def _leave(pubsub: Any) -> None:
    if pubsub is not None:
        with contextlib.suppress(Exception):
            await pubsub.unsubscribe()
            await pubsub.aclose()


async def _subscribe(session: AsyncSession, redis: Any, deployment: dict[str, Any]) -> Any:
    await session.commit()
    command_id = (
        await session.execute(
            text(
                "SELECT coalesce(c.command_id, d.command_id) FROM deployments d "
                "LEFT JOIN change_sets c ON c.id = d.change_set_id WHERE d.id = :d"
            ),
            {"d": deployment["id"]},
        )
    ).scalar_one_or_none()
    if not command_id:
        return None
    pubsub = redis.pubsub()
    await pubsub.subscribe(_PROGRESS_CHANNEL.format(command_id=command_id))
    return pubsub


async def _new_lines(pubsub: Any, *, seconds: float) -> list[str]:
    """What the agent said in the next moments, without repeating itself."""
    lines: list[str] = []
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0 and len(lines) < 200:
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=left)
        if message is None:
            continue
        with contextlib.suppress(TypeError, ValueError, AttributeError):
            raw = message["data"]
            data = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
            said = str((data.get("data") or data).get("message") or "").strip()
            if said and (not lines or lines[-1] != said):
                lines.append(said)
    return lines


# ─── what a failure leaves behind ─────────────────────────────────────────────


async def leave_nothing_behind(
    session: AsyncSession, run: AutonomousDeployment, *, stage: str, context: Any = None
) -> str:
    """Take down what this run had made in a cloud when nothing there has ever worked, and say what became of it.

    A half-made network with a database in it costs money every hour and is of no use to anybody. Where something had worked
    before, it stays: a person decides about that, because their data may be in it.
    """
    left = (
        await session.execute(
            text(
                "SELECT d.id, e.name FROM deployments d JOIN environments e ON e.id = d.environment_id "  # noqa: S608
                "WHERE d.project_id = :p AND d.created_at >= :since AND d.delivery ->> 'cloud' = 'aws' "
                f"AND {LEFT_SOMETHING} AND NOT EXISTS (SELECT 1 FROM deployments g WHERE g.environment_id = d.environment_id "
                "AND g.manifests = d.manifests AND g.created_at > d.created_at AND g.status = 'applied' "
                "AND (g.delivery ->> 'destroy')::boolean) ORDER BY d.created_at DESC LIMIT 1"
            ),
            {"p": run.project_id, "since": run.created_at},
        )
    ).first()
    if left is None:
        return ""
    page = "It is under Deployments, where you can take it down."
    try:
        async with engineer(session, run, context, stage=stage) as helper:
            await log(
                session, run, context, stage, "Taking down what was already made in AWS, so that it costs nothing"
            )
            started = await helper.client.remove_leftovers(run.project_id, str(left.id), environment=str(left.name))
            ended = await _follow(session, run, context, stage, helper.client, started, patient=False)
    except Exception as error:  # noqa: BLE001 - the failure itself is what has to be reported, with this beside it
        logger.info("what %s left behind stays: %s", run.id, error)
        return f"A part was already made in AWS, and it may cost money: {error} {page}"
    if ended["status"] == "applied":
        return "What had already been made in AWS is taken down again, so it costs you nothing."
    if ended["status"] in _WAITING:
        return f"A part was already made in AWS and costs money. Taking it down waits for your yes. {page}"
    reason = (ended.get("report") or {}).get("error") or "it did not say why"
    return f"A part was already made in AWS and could not be taken down ({str(reason)[:300]}). {page}"


# ─── repair ───────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class Repair:
    """What was found and done about a failure. `retry` says whether trying the stage again makes sense."""

    retry: bool
    message: str
    diagnosis: dict[str, Any] = field(default_factory=dict)


def same_error(message: str, details: Any) -> str:
    """What an error is recognised by when it comes back: its first line, without the numbers that change each time."""
    output = str(details.get("output") or "") if isinstance(details, dict) else ""
    return re.sub(r"[\d\s]+", " ", reason_in(output, lines=2) or message)[:300].strip().lower()


def may_repair(errors: Sequence[str], error: str) -> bool:
    return list(errors).count(error) < MAX_REPAIRS and len(errors) < MAX_REPAIRS_IN_ALL


def continue_from(run: AutonomousDeployment, stages: Sequence[Any], failed: int, changed: Sequence[str]) -> int:
    """Which stage comes next after a repair: the first one that had delivered a file which is different now.

    A changed file that no step names is part of the application itself, and every step so far has delivered that.
    """
    steps = plan_steps(run)
    named = {str(path) for step in steps for path in step.get("files") or []}
    for index, stage in enumerate(stages[:failed]):
        if stage.status in ("failed", "skipped"):
            continue
        if stage.stage_name == STAGE_GITHUB_RELEASE:
            return index
        if stage.stage_name == STAGE_VERCEL_DEPLOY:
            own = {str(path) for step in steps if step.get("kind") == "vercel" for path in step.get("files") or []}
            if set(changed) & own or set(changed) - named or not steps:
                return index
        if stage.stage_name.startswith(DELIVERY_STAGE_PREFIX):
            step = steps[int(stage.stage_name.removeprefix(DELIVERY_STAGE_PREFIX)) - 1]
            if set(changed) & {str(path) for path in step.get("files") or []} or set(changed) - named:
                return index
    return failed


async def repair_failure(
    session: AsyncSession,
    run: AutonomousDeployment,
    *,
    stage: str,
    details: dict[str, Any],
    message: str,
    workspace_path: Path,
    context: Any = None,
) -> Repair:
    """Diagnose a failed stage from its exact output, and rewrite the files that caused it.

    Returns without a retry when no file can fix it: Docker that is not running, a missing password.
    """
    if details.get("user_must"):
        return Repair(False, message)
    run.primary_error = {
        "stage_name": stage,
        "message": message,
        "details": {k: v for k, v in details.items() if k != "live"},
    }
    flag_modified(run, "primary_error")
    await session.commit()
    try:
        async with engineer(session, run, context, stage=stage) as helper:
            # The agent reports into a deployment of ours. What a platform calls its deployment is no name we know, and
            # everything it printed is in the stage's log.
            ours = details.get("deployment_id") if stage.startswith(DELIVERY_STAGE_PREFIX) else None
            found = await helper.client.diagnose(run.project_id, run_id=run.id, deployment_id=ours)
        diagnosis = found["diagnosis"]
        configuration = {**(run.configuration or {}), "plan_id": found["plan"]["id"]}
        if not configuration.get("plan_steps"):
            configuration["plan_steps"] = found["plan"]["delivery"]
        run.configuration = configuration
        flag_modified(run, "configuration")
        await session.commit()
        await log(session, run, context, stage, f"Cause: {diagnosis['cause']}", "WARN")
        if not diagnosis.get("changes"):
            return Repair(
                False,
                "What you have to do: " + " ".join(diagnosis.get("user_must") or []),
                diagnosis,
            )
        await log(
            session,
            run,
            context,
            stage,
            "Repairing " + "; ".join(f"{c['path']}: {c['why']}" for c in diagnosis["changes"]),
        )
        await write_planned_files(
            session, run, workspace_path=workspace_path, context=context, repair=True, stage=stage
        )
    except Exception as error:  # noqa: BLE001 - a repair that fails leaves the original failure to be reported
        logger.warning("repair of %s failed: %s", stage, error, exc_info=True)
        return Repair(False, f"The engineer could not repair this: {error}")
    return Repair(True, str(diagnosis["what_happened"]), diagnosis)
