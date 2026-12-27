# SPDX-License-Identifier: Apache-2.0
"""Bringing a project online, from the first question to the address that answers.

One step does all of it. It looks at the plan, the values and the run each time it is asked, and names the next call. The
calls are the ones the deploy page makes, so the page shows every bit of it as if somebody had pressed the buttons.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from typing import Any, Final

from ...core.deployed import LEFT_SOMETHING
from ...core.feasibility import check_plan
from ...core.plan_store import PlanState, is_for_this_code, list_plans, load_plan
from ...core.project_source import APPROVAL, HERE, project_source
from ..doing import PROJECT, VAULT, Ability, Call, Cannot, Ctx, Now, Show, Spot
from .values import in_the_vault, missing_values, store_placeholders, stored_values

#: Where people say it should go: the kinds of step that go there, and how an option of a question is recognised.
WHERE: Final[Mapping[str, tuple[frozenset[str], re.Pattern[str]]]] = {
    "this computer": (
        frozenset({"docker", "compose"}),
        re.compile(r"this computer|own computer|locally|\bdocker\b", re.I),
    ),
    "vercel": (frozenset({"vercel"}), re.compile(r"\bvercel\b", re.I)),
    "cloudflare": (frozenset({"cloudflare"}), re.compile(r"\bcloudflare\b", re.I)),
    "aws": (frozenset({"opentofu"}), re.compile(r"\baws\b|amazon", re.I)),
    "kubernetes": (frozenset({"kubernetes", "helm"}), re.compile(r"kubernetes|\bcluster\b", re.I)),
    "github": (frozenset({"github"}), re.compile(r"\bgithub\b", re.I)),
}
_SAME: Final = {
    "local": "this computer",
    "locally": "this computer",
    "docker": "this computer",
    "my pc": "this computer",
    "my computer": "this computer",
    "the user's computer": "this computer",
    "cloudflare pages": "cloudflare",
    "amazon": "aws",
    "cluster": "kubernetes",
}
_LOGIN: Final = {"github": "github", "vercel": "vercel", "cloudflare": "cloudflare", "aws": "aws"}
_DOING: Final = {
    "consulting": "I am reading the whole project.",
    "choosing_files": "I am working out which files it needs.",
    "writing_prompt": "I am writing down what each file has to do.",
    "writing_files": "I am writing the files.",
    "diagnosing": "I am looking for the cause of a failure.",
    "improving": "I am thinking about what could be better.",
}


def place(args: Mapping[str, str]) -> str:
    said = (args.get("where") or "").strip().lower()
    return _SAME.get(said, said)


async def _deploy(ctx: Ctx) -> Now:
    where = place(ctx.args)
    if where and where not in WHERE:
        raise Cannot("no-such-place", f"I cannot deploy to '{where}'. I can deploy to {', '.join(WHERE)}.")
    if ctx.kept.get("run_id"):
        # It reads the project once more itself, and that is no reason to go back to the beginning.
        return await _follow(ctx, uuid.UUID(ctx.kept["run_id"]))
    if (first := await _files_are_here(ctx)) is not None:
        return first
    environment = await _environment(ctx)
    if isinstance(environment, Now):
        return environment
    if environment.kind == "production" and ctx.word("live") != "yes":
        return Now(
            "ask",
            f"This goes to '{environment.name}', which is the real thing for real users. Shall I go live?",
            choices=(("yes", "Go live"), ("stop", "Not now")),
            key="live",
        )
    plan = await _the_plan(ctx, where)
    if isinstance(plan, Now):
        return plan
    if (step := _next_of_the_plan(ctx, plan, where)) is not None:
        return step
    return await _begin(ctx, plan, environment)


async def _files_are_here(ctx: Ctx) -> Now | None:
    source = await project_source(ctx.session, ctx.project)
    if source is None:
        raise Cannot("no-project", "The project is gone.")
    if source.state == HERE:
        if source.elsewhere and ctx.word("after") == "yes":
            # Somebody has started it in the right folder. It has to read that one before anything is planned.
            ctx.kept["words"].pop("after")
            say = "Reading the project in its own folder."
            return Now("do", say, Show(f"{ctx.path}/deploy"), (Call("POST", f"{ctx.path}/source"),))
        if source.elsewhere:
            raise Cannot(
                "agent-elsewhere",
                f"The agent on your computer works in {source.agent_folder}, and the project is in {source.folder}. Stop it and start it "
                f'for the right folder: `forgeops-agent run --workspace "{source.folder}"`.',
            )
        return None
    show = Show(f"{ctx.path}/deploy")
    if source.state == APPROVAL:
        return Now("user", "Copying the project waits for your yes on the approvals page.", Show("/approvals"))
    if not source.agent_connected:
        raise Cannot("no-agent", source.for_people())
    if source.busy:
        return Now("wait", source.for_people().split(".")[0] + ".", show)
    if ctx.kept.get("read_asked") and source.problem:
        raise Cannot("not-read", source.for_people())
    if ctx.kept.get("read_asked"):
        return Now("wait", "Waiting for the agent to read the project.", show)
    ctx.kept["read_asked"] = True
    return Now("do", "Getting and reading the project.", show, (Call("POST", f"{ctx.path}/source"),))


async def _environment(ctx: Ctx) -> Any:
    found = await ctx.environment(needed=False)
    if found is not None:
        return found
    name = ctx.arg("environment").lower() or "development"
    kind = name if name in VAULT else "development"
    # The same choice the deploy page makes: a try on one's own needs nobody's yes, and the real thing does.
    body = {"name": name, "kind": kind, "requires_approval": kind == "production"}
    return Now(
        "do",
        f"Adding the environment '{name}'.",
        Show(ctx.path, (Spot("label:Name", name), Spot("label:Kind", kind), Spot("text:Add environment"))),
        (Call("POST", f"{ctx.path}/environments", body),),
    )


async def _the_plan(ctx: Ctx, where: str) -> PlanState | Now:
    if ctx.kept.get("plan_id"):
        plan = await load_plan(ctx.session, plan_id=uuid.UUID(ctx.kept["plan_id"]))
        if plan is not None and plan.project_id == ctx.project:
            return plan
    wish = ctx.arg("wish")
    if not wish and ctx.arg("plan") != "new":
        latest = next(iter(await list_plans(ctx.session, project_id=ctx.project, limit=1)), None)
        if latest is not None and await _still_good(ctx, latest, where):
            ctx.kept["plan_id"] = str(latest.id)
            return latest
    said = " ".join(one for one in (f"Deploy it to {_in_words(where)}." if where else "", wish) if one)
    body = {"mode": "automatic", "wish": said}
    say = "Planning the deployment."
    show = _plan_page(ctx, "open:Automatic", "testid:start-plan")
    return Now("do", say, show, (Call("POST", f"{ctx.path}/plans", body, {"id": "plan_id"}),))


def _in_words(where: str) -> str:
    return {
        "this computer": "this computer, with Docker",
        "aws": "AWS",
        "vercel": "Vercel",
        "cloudflare": "Cloudflare Pages",
        "github": "GitHub",
        "kubernetes": "the Kubernetes cluster",
    }.get(where, where)


async def _still_good(ctx: Ctx, plan: PlanState, where: str) -> bool:
    """A finished plan that goes to the wished place is not made a second time. Each plan costs four questions to the model."""
    if not plan.reached("chosen") or not plan.delivery or not await is_for_this_code(ctx.session, plan):
        return False
    return not where or bool({step.kind for step in plan.delivery} & WHERE[where][0])


#: Where the page says what the engineer is thinking about.
_THINKING: Final = "testid:engineer-working"


def _plan_page(ctx: Ctx, *spots: str) -> Show:
    return Show(f"{ctx.path}/deploy", tuple(Spot(at) for at in spots))


def _next_of_the_plan(ctx: Ctx, plan: PlanState, where: str) -> Now | None:
    """What the plan needs before it can be carried out. None when it is ready."""
    path, show = f"/plans/{plan.id}", _plan_page(ctx, _THINKING)
    if plan.at_work:
        return Now("wait", _DOING.get(str(plan.working), "I am working on the plan."), show)
    if plan.stage == "created":
        return Now("do", "Reading the whole project.", show, (Call("STREAM", f"{path}/consult"),))
    if plan.stage == "consulted":
        answers = _answers(plan, where)
        body = {"answers": answers, "decide_for_me": True}
        decide = _plan_page(ctx, "testid:decide-for-me")
        return Now("do", "Deciding what is open.", decide, (Call("PUT", f"{path}/answers", body),))
    if plan.stage == "answered":
        return Now("do", "Working out which files it needs.", show, (Call("STREAM", f"{path}/files"),))
    if plan.stage == "proposed":
        done = _plan_page(ctx, "testid:files-done")
        return Now("do", "Taking the files as proposed.", done, (Call("PUT", f"{path}/files", {"files": []}),))
    if plan.stage == "chosen" and any(file.include for file in plan.files):
        write = _plan_page(ctx, "testid:generate-prompt", _THINKING)
        return Now("do", "Writing down what each file has to do.", write, (Call("STREAM", f"{path}/prompt"),))
    return None


def _answers(plan: PlanState, where: str) -> dict[str, Any]:
    """The user's own words count for the question of where it goes. The rest is left to the engineer."""
    if not where:
        return {}
    for question in plan.questions:
        if question.topic != "target":
            continue
        fits = [option for option in question.options if WHERE[where][1].search(option.label)]
        if fits:
            # An option that names only this place comes before one that names it among others.
            best = min(fits, key=lambda o: sum(bool(words.search(o.label)) for _, words in WHERE.values()))
            return {question.id: {"choice": [best.id]}}
        if not question.options:
            return {question.id: {"text": f"To {_in_words(where)}."}}
    return {}


async def _begin(ctx: Ctx, plan: PlanState, environment: Any) -> Now:
    if plan.problem and plan.stage != "generated" and not plan.delivery:
        raise Cannot("plan-failed", plan.problem)
    verdict = await check_plan(ctx.session, plan=plan, environment_id=environment.id, user_id=ctx.user_id)
    for one in verdict.obstacles:
        code = one.code if one.code.startswith("no-") or one.code in {"old-agent", "aws-sign-in"} else "impossible"
        raise Cannot(code, one.text())
    kinds = {step.kind for step in plan.delivery}
    if not kinds - {"manual"}:
        raise Cannot("impossible", "This plan has no step that ForgeOps can carry out. Plan it for another place.")
    if (values := await _values(ctx, plan, environment)) is not None:
        return values
    project = await ctx.named_project("")
    body: dict[str, Any] = {
        "strategy": "plan",
        "plan_id": str(plan.id),
        "environment_id": str(environment.id),
        # The same key for the same attempt, so a lost answer does not start it twice.
        "idempotency_key": f"job-{ctx.job_id}-{ctx.step_id}-{int(ctx.kept.get('attempt', 0))}",
    }
    if "github" in kinds:
        body["github_config"] = _github(project)
    if "vercel" in kinds:
        body["vercel_config"] = {
            "project_name": _slug(project.name),
            "production_deploy": environment.kind == "production",
        }
    runs = f"{ctx.path}/autonomous-deploy"
    calls = (Call("POST", runs, body, {"id": "run_id"}), Call("POST", f"{runs}/{{run_id}}/start"))
    ready = _plan_page(ctx, "testid:prompt-done", "testid:start-automatic")
    return Now("do", "Starting the deployment.", ready, calls)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "app"


def _github(project: Any) -> dict[str, Any]:
    known = re.search(r"github\.com[/:]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", project.repo_url or "")
    return {
        "repository_mode": "existing" if known else "new",
        "repository_visibility": "private",
        "branch_mode": "existing",
        "repository_name": known.group(1) if known else _slug(project.name),
        "target_branch": None if known else "main",
        "publishing_mode": "pull_request" if known else "direct_push",
        "commit_message": "Add the deployment prepared with ForgeOps",
    }


async def _values(ctx: Ctx, plan: PlanState, environment: Any) -> Now | None:
    """What the application needs and nobody has stored. It is asked about before anything is built."""
    missing = missing_values(plan, await stored_values(ctx, environment))
    if not missing or ctx.word("values") == "without":
        return None
    # The agent reads the project's own .env file. Whether the names are in it only the agent can see.
    if await ctx.one(
        "SELECT 1 FROM file_tree WHERE project_id = :p AND path ~ '(^|/)\\.env(\\.local|\\.production|\\.development)?$'",
        p=ctx.project,
    ):
        return None
    vault, listed = VAULT.get(environment.kind, "dev"), ", ".join(missing)
    if ctx.word("values") == "test" or ctx.arg("missing_values").lower().startswith("test"):
        say = f"Filling in test values for {listed}."
        return Now("do", say, in_the_vault(ctx, vault, missing), store_placeholders(ctx.project, vault, missing))
    if ctx.word("values") == "mine":
        say = f"Type the value of {missing[0]} into this field and press 'Store secret'. I do not see it, and go on by myself."
        return Now("user", say, in_the_vault(ctx, vault, missing[:1], press=False))
    return Now(
        "ask",
        f"The application needs {listed}, and only you have {'it' if len(missing) == 1 else 'them'}. With test values it starts, and what needs "
        "the services behind them does not work yet.",
        choices=(("test", "Use test values"), ("mine", "I enter them"), ("without", "Go on without")),
        key="values",
    )


# ─── a run ────────────────────────────────────────────────────────────────────


async def _follow(ctx: Ctx, run_id: uuid.UUID) -> Now:
    run = await ctx.one(
        "SELECT status, current_stage, error_summary, configuration FROM autonomous_deployments WHERE id = :r AND project_id = :p",
        r=run_id,
        p=ctx.project,
    )
    if run is None:
        raise Cannot("run-gone", "The deployment is gone.")
    page = f"{ctx.path}/autonomous-deploy/{run_id}"
    show = Show(page, (Spot("now:run-gates"),))
    if run.status == "succeeded":
        return Now("done", await _where_it_is(ctx, run_id), show, link=(page, "See the deployment"))
    if run.status in {"cancelled", "cancelling"}:
        raise Cannot("stopped", "The deployment was stopped.")
    if run.status in {"failed", "rolled_back"}:
        raise Cannot("run-failed", str(run.error_summary or "The deployment failed, and no reason was given.")[:4000])
    planned = await ctx.one(
        "SELECT id, (report -> 'estimate' ->> 'monthly')::float AS monthly FROM deployments WHERE project_id = :p AND "
        "status = 'planned' ORDER BY created_at DESC LIMIT 1",
        p=ctx.project,
    )
    if planned is not None:
        cost = f" It costs about ${planned.monthly:.2f} a month." if planned.monthly else ""
        return Now(
            "user", f"This makes something in your cloud account.{cost} Look at it, and say yes on this page.", show
        )
    if await ctx.one("SELECT 1 FROM change_sets WHERE project_id = :p AND status = 'pending_approval'", p=ctx.project):
        return Now("user", "This waits for a yes on the approvals page.", Show("/approvals"))
    line = await ctx.one(
        "SELECT message FROM autonomous_deployment_logs WHERE run_id = :r ORDER BY log_seq DESC LIMIT 1", r=run_id
    )
    return Now("wait", str(line.message)[:160] if line else "It is starting.", show)


async def _where_it_is(ctx: Ctx, run_id: uuid.UUID) -> str:
    rows = await ctx.rows(
        "SELECT DISTINCT d.report ->> 'address' AS address FROM deployments d JOIN autonomous_deployments r ON r.id = :r "
        "WHERE d.project_id = r.project_id AND d.status = 'applied' AND d.created_at >= r.created_at "
        "AND d.report ->> 'address' IS NOT NULL",
        r=run_id,
    )
    addresses = [f"[{row.address}]({row.address})" for row in rows]
    return f"It runs, and I have opened it: {', '.join(addresses)}." if addresses else "It runs."


async def _deploy_again(ctx: Ctx) -> Now:
    if ctx.kept.get("run_id"):
        return await _follow(ctx, uuid.UUID(ctx.kept["run_id"]))
    run = await ctx.one(
        "SELECT id, status FROM autonomous_deployments WHERE project_id = :p ORDER BY created_at DESC LIMIT 1",
        p=ctx.project,
    )
    if run is None:
        raise Cannot("no-run", "Nothing was deployed yet. It has to be planned first.")
    if run.status in {"pending", "running"}:
        ctx.kept["run_id"] = str(run.id)
        return await _follow(ctx, run.id)
    runs = f"{ctx.path}/autonomous-deploy"
    if run.status == "succeeded":
        raise Cannot(
            "no-run", "The last deployment worked, so there is nothing to repeat. Plan a new one to change something."
        )
    calls = (Call("POST", f"{runs}/{run.id}/retry", None, {"id": "run_id"}), Call("POST", f"{runs}/{{run_id}}/start"))
    show = Show(f"{runs}/{run.id}", (Spot("testid:retry-run"),))
    return Now("do", "Starting it again.", show, calls)


async def _stop(ctx: Ctx) -> Now:
    run = await ctx.one(
        "SELECT id, status FROM autonomous_deployments WHERE project_id = :p ORDER BY created_at DESC LIMIT 1",
        p=ctx.project,
    )
    if run is None or run.status not in {"pending", "running", "cancelling"}:
        return Now("done", "No deployment is running.")
    page = f"{ctx.path}/autonomous-deploy/{run.id}"
    if ctx.kept.get("did"):
        return Now("wait", "It is being stopped.", Show(page))
    return Now(
        "do", "Stopping the deployment.", Show(page, (Spot("testid:cancel-run"),)), (Call("POST", f"{page}/cancel"),)
    )


# ─── what runs ────────────────────────────────────────────────────────────────


async def _what_runs(ctx: Ctx, *, there: bool = True) -> list[Any]:
    rows = await ctx.rows(
        "SELECT * FROM (SELECT DISTINCT ON (d.environment_id, d.delivery ->> 'kind', d.manifests ->> 0) d.id, e.name, d.status, "  # noqa: S608
        f"d.delivery ->> 'kind' AS kind, d.delivery ->> 'title' AS title, {LEFT_SOMETHING} AS there FROM deployments d "
        "JOIN environments e ON e.id = d.environment_id WHERE d.project_id = :p AND d.status <> 'discarded' "
        "AND d.delivery ->> 'forgotten' IS NULL "
        "ORDER BY d.environment_id, d.delivery ->> 'kind', d.manifests ->> 0, d.created_at DESC) one",
        p=ctx.project,
    )
    return [row for row in rows if bool(row.there) is there]


async def _which(ctx: Ctx, *, there: bool = True) -> Any:
    """The deployment that is meant: the one named, or the only one."""
    wanted = ctx.arg("deployment").lower()
    if kept := ctx.kept.get("row"):
        return await ctx.one(
            "SELECT d.id, e.name, d.status, d.delivery ->> 'kind' AS kind, d.delivery ->> 'title' AS title, d.report, d.environment_id "
            "FROM deployments d JOIN environments e ON e.id = d.environment_id WHERE d.id = CAST(:i AS uuid)",
            i=kept,
        )
    found = await _what_runs(ctx, there=there)
    if not found:
        raise Cannot("nothing-there", "Nothing of this project runs." if there else "There is nothing to clear away.")
    named = [
        r for r in found if wanted and (wanted in f"{r.title} in {r.name} {r.kind}".lower() or r.name.lower() in wanted)
    ]
    if len(named or found) > 1:
        listed = "; ".join(f"'{r.title or r.kind}' in {r.name}" for r in named or found)
        raise Cannot("which-one", f"More than one could be meant: {listed}.")
    row = (named or found)[0]
    ctx.kept["row"] = str(row.id)
    return row


async def _take_down(ctx: Ctx) -> Now:
    row = await _which(ctx)
    what = f"'{row.title or 'the deployment'}' in {row.name}"
    page = f"{ctx.path}/deployments/{row.id}"
    if ctx.kept.get("did"):
        last = await ctx.one(
            "SELECT status, report ->> 'error' AS error FROM deployments d WHERE project_id = :p "
            "AND (delivery ->> 'destroy')::boolean AND created_at >= CAST(CAST(:b AS text) AS timestamptz) ORDER BY created_at DESC LIMIT 1",
            p=ctx.project,
            b=ctx.began,
        )
        if last is None or last.status == "applied":
            return Now("done", f"{what} is taken down.", Show("/deployments"))
        if last.status in {"failed", "rolled_back", "rejected"}:
            raise Cannot("not-taken-down", last.error or f"{what} could not be taken down.")
        if last.status == "pending_approval":
            return Now("user", "Taking it down waits for a yes on the approvals page.", Show("/approvals"))
        return Now("wait", f"Taking {what} down.", Show("/deployments"))
    call = Call("POST", f"{page}/take-down", {"confirm": row.name})
    show = Show(page, (Spot("testid:take-down"), Spot("testid:take-down-name", row.name), Spot("testid:take-down-go")))
    return Now("do", f"Taking {what} down.", show, (call,))


def _act(action: str, say: str, done: str) -> Any:
    async def run(ctx: Ctx) -> Now:
        row = await _which(ctx)
        what = f"'{row.title or 'the deployment'}' in {row.name}"
        page = f"{ctx.path}/deployments/{row.id}"
        call = Call("POST", f"{page}/actions", {"action": action})
        spot = Spot(f"testid:act-{action}")
        return await ctx.carried_out(
            call, say=f"{say} {what}.", done=f"{what} {done}.", show=Show(page, (spot,)), link=(page, "See it")
        )

    return run


async def _scalar(ctx: Ctx, query: str, **values: Any) -> Any:
    row = await ctx.one(query, **values)
    return row[0] if row else None


async def _go_back(ctx: Ctx) -> Now:
    row = await _which(ctx)
    page = f"{ctx.path}/deployments/{row.id}"
    earlier = ctx.kept.get("earlier") or await _scalar(
        ctx,
        "SELECT d.id::text FROM deployments d JOIN deployments now ON now.id = CAST(:d AS uuid) AND "
        "now.environment_id = d.environment_id WHERE d.id <> now.id AND d.created_at < now.created_at AND d.status = 'applied' "
        "AND d.healthy AND coalesce((d.delivery ->> 'destroy')::boolean, false) = false ORDER BY d.created_at DESC LIMIT 1",
        d=str(row.id),
    )
    if not earlier:
        raise Cannot("no-earlier", "There is no earlier version that worked.")
    ctx.kept["earlier"] = earlier
    call = Call("POST", f"{ctx.path}/deployments/{earlier}/go-back")
    say = "Going back to the version before."
    return await ctx.carried_out(call, say=say, done="The earlier version is back.", show=Show(page), again=False)


async def _forget(ctx: Ctx) -> Now:
    rows = await _what_runs(ctx, there=False)
    if not rows:
        return Now("done", "The list holds nothing that does not run.", Show("/deployments"))
    calls = tuple(Call("POST", f"{ctx.path}/deployments/{row.id}/forget") for row in rows[:20])
    show = Show("/deployments", (Spot("text:Remove from this list"),))
    return ctx.once(*calls, say="Clearing the list.", done="What does not run is out of the list.", show=show)


async def _promote(ctx: Ctx) -> Now:
    environment = await ctx.environment()
    call = Call(
        "POST",
        f"{ctx.path}/releases/promote",
        {"source_environment_id": str(environment.id), "reason": "Asked for in the chat"},
    )
    say = f"Bringing what runs in '{environment.name}' to the next environment."
    return await ctx.carried_out(call, say=say, done="It is in the next environment.", show=Show(ctx.path), again=False)


async def _roll_back(ctx: Ctx) -> Now:
    environment = await ctx.environment()
    call = Call(
        "POST",
        f"{ctx.path}/releases/rollback",
        {"environment_id": str(environment.id), "reason": "Asked for in the chat"},
    )
    say = f"Bringing '{environment.name}' back to the last version that worked."
    return await ctx.carried_out(
        call,
        say=say,
        done=f"'{environment.name}' is back at the last version that worked.",
        show=Show(ctx.path),
        again=False,
    )


# ─── the list ─────────────────────────────────────────────────────────────────


def _needs(args: Mapping[str, str]) -> frozenset[str]:
    where = place(args)
    # Also for Vercel and GitHub: a run begins with the agent reading the project as it is at that moment.
    return frozenset({"project", "agent"} | ({_LOGIN[where]} if where in _LOGIN else set()))


def _which_label(verb: str) -> Any:
    return lambda a: f"{verb} {repr(a['deployment']) if a.get('deployment') else 'what runs'}"


_NAMED: Final = {
    "deployment": "its title and environment as they stand in RIGHT NOW, or nothing when there is only one"
}

ABILITIES: Final = (
    Ability(
        "deploy",
        "plan, build and deliver the project and wait until it answers. It reads the project first, makes the plan and the files, and "
        "repairs what fails. This is the one step for 'deploy it'",
        _deploy,
        {
            "where": "one of: " + ", ".join(WHERE) + "; or nothing when the user did not say",
            "environment": "its name, or nothing for the first one",
            "wish": "what the user wants different, in their words, or nothing",
            "plan": "'new' to plan it anew; nothing uses a finished plan that fits",
            "missing_values": "'test values' when the user agreed to made-up ones",
        },
        care="yes",
        needs=_needs,
        label=lambda a: f"Deploy it{' to ' + _in_words(place(a)) if place(a) else ''}",
    ),
    Ability(
        "deploy_again",
        "start the deployment that failed once more, with the files and values as they are now, and wait for it",
        _deploy_again,
        care="yes",
        label=lambda _: "Deploy it again",
    ),
    Ability(
        "stop_deployment",
        "stop the deployment that is running",
        _stop,
        care="yes",
        label=lambda _: "Stop the deployment",
    ),
    Ability(
        "take_down",
        "remove everything a deployment has made, at the place where it runs",
        _take_down,
        _NAMED,
        care="alone",
        label=_which_label("Take down"),
        means="What it made is deleted for good, and so is what is stored in it.",
    ),
    Ability(
        "restart",
        "start a deployment's containers or services again",
        _act("restart", "Restarting", "was started again"),
        _NAMED,
        care="yes",
        label=_which_label("Restart"),
    ),
    Ability(
        "pause",
        "stop a deployment for now, and keep what is stored",
        _act("pause", "Pausing", "is paused"),
        _NAMED,
        care="yes",
        label=_which_label("Pause"),
    ),
    Ability(
        "resume",
        "start a paused deployment",
        _act("resume", "Starting", "runs again"),
        _NAMED,
        care="yes",
        label=_which_label("Start"),
    ),
    Ability(
        "go_back",
        "bring back the version of a deployment before the one that runs",
        _go_back,
        _NAMED,
        care="yes",
        label=_which_label("Go back to the earlier version of"),
    ),
    Ability(
        "clear_deployments",
        "leave out of the list what does not run",
        _forget,
        care="yes",
        needs=PROJECT,
        label=lambda _: "Clear what does not run from the list",
    ),
    Ability(
        "promote",
        "bring what runs in one environment to the next one",
        _promote,
        {"environment": "where it runs now"},
        ("environment",),
        care="alone",
        label=lambda a: f"Bring '{a.get('environment')}' to the next environment",
        means="The next environment may be the one real users see.",
    ),
    Ability(
        "roll_back",
        "bring an environment back to the last version that worked",
        _roll_back,
        {"environment": "its name"},
        ("environment",),
        care="yes",
        label=lambda a: f"Roll '{a.get('environment')}' back",
    ),
)
