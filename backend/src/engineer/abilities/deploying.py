# SPDX-License-Identifier: Apache-2.0
"""Bringing a project online, from the first question to the address that answers.

One step does all of it. It looks at the plan, the values and the run each time it is asked, and names the next call. The
calls are the ones the deploy page makes, so the page shows every bit of it as if somebody had pressed the buttons.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

from ...core.deployed import LEFT_SOMETHING
from ...core.feasibility import Obstacle, check_plan
from ...core.places import BY_ID, PLACES, in_words, missing_places, place_of, place_of_option, places_named
from ...core.plan_contract import Answer, DeliveryStep
from ...core.plan_store import PlanState, is_for_this_code, list_plans, load_plan
from ...core.project_source import APPROVAL, HERE, project_source
from ...core.repository_names import repository_slug
from ...core.where_it_is import in_words as said_of_places
from ...core.where_it_is import places_of
from ..checks import applicable_questions, fill_recommended
from ..doing import PROJECT, VAULT, Ability, Call, Cannot, Ctx, Now, Show, Spot
from .accounts import connected
from .projects import nothing_there
from .values import in_the_vault, missing_values, store_placeholders, stored_values

_DOING: Final = {
    "consulting": "I am reading the whole project.",
    "choosing_files": "I am working out which files it needs.",
    "writing_prompt": "I am writing down what each file has to do.",
    "writing_files": "I am writing the files.",
    "diagnosing": "I am looking for the cause of a failure.",
    "improving": "I am thinking about what could be better.",
}


def places(args: Mapping[str, str]) -> list[str]:
    return places_named(args.get("where") or "")[0]


# ─── the two ways ─────────────────────────────────────────────────────────────

#: What somebody can answer after each step of "Step by step".
_GO, _MINE, _REST = "go", "mine", "rest"


def by_steps(ctx: Ctx) -> bool:
    """Whether they want to see every step and say yes to it. Once they have had enough of that, the rest goes by itself."""
    return ctx.arg("mode").lower().startswith("step") and _REST not in (ctx.kept.get("words") or {}).values()


def _page(ctx: Ctx) -> str:
    """The page of the plan, in the way it is gone. Without it the page shows "Step by step", whatever is being done."""
    return f"{ctx.path}/deploy?mode={'manual' if by_steps(ctx) else 'automatic'}"


def _look_first(ctx: Ctx, key: str, say: str, show: Show, *, mine: str = "") -> Now | None:
    """Shows what comes next and waits for a yes. None when they have said it, or do not want to be asked."""
    if not by_steps(ctx) or ctx.word(f"step:{key}") == _GO:
        return None
    if mine and ctx.word(f"step:{key}") == _MINE:
        return Now("user", f"{mine} I go on by myself as soon as that is done.", show)
    own = ((_MINE, "I do this one myself"),) if mine else ()
    return Now(
        "ask",
        say,
        show,
        choices=((_GO, "Go on"), *own, (_REST, "Do the rest by yourself"), ("stop", "Stop")),
        key=f"step:{key}",
    )


async def _deploy(ctx: Ctx) -> Now:
    wanted, unknown = places_named(ctx.arg("where"))
    if unknown:
        listed = ", ".join(place.name for place in PLACES)
        raise Cannot("no-such-place", f"I cannot deploy to '{unknown[0]}'. I can deploy to {listed}.")
    if not wanted:
        wanted = places_named((ctx.word("where") or "").replace("+", ","))[0]
    if not wanted and not _begun(ctx) and (asked := await _where_to(ctx)) is not None:
        return asked
    if ctx.kept.get("run_id"):
        # It reads the project once more itself, and that is no reason to go back to the beginning.
        now = await _follow(ctx, uuid.UUID(ctx.kept["run_id"]))
        if now.kind != "done" or not _one_more(ctx, now):
            return now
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
    plan = await _the_plan(ctx, wanted)
    if isinstance(plan, Now):
        return plan
    if (step := _next_of_the_plan(ctx, plan, wanted)) is not None:
        return step
    if by_steps(ctx) and (written := await _the_files(ctx, plan)) is not None:
        return written
    if (asked := _what_cannot_go(ctx, plan, wanted)) is not None:
        return asked
    return await _begin(ctx, plan, environment, wanted)


async def _where_to(ctx: Ctx) -> Now | None:
    """Nobody said where it goes, and it goes nowhere yet. That is theirs to say: each place is another account, and one costs money."""
    if ctx.word("where") or ctx.arg("wish"):
        return None
    if await ctx.one(
        "SELECT 1 FROM deployment_plans WHERE project_id = :p AND delivery <> '[]'::jsonb LIMIT 1", p=ctx.project
    ):
        return None  # it goes where it went before
    there = {one for one in ("github", "vercel", "cloudflare", "aws") if await connected(ctx, one)}
    offered = [
        (
            p.id,
            p.label.split(",")[0] + ("" if not p.account or p.account in there else " (I ask you to connect it first)"),
        )
        for p in PLACES
        if p.id != "kubernetes"
    ]
    return Now(
        "ask",
        "Where shall it go? Choose one or several. On your own computer it costs nothing, and it shows whether everything builds.",
        choices=(*offered, ("decide", "Decide for me"), ("stop", "Stop")),
        many=True,
        key="where",
    )


def _begun(ctx: Ctx) -> bool:
    return bool(ctx.kept.get("fresh") or ctx.kept.get("plan_id") or ctx.kept.get("run_id"))


async def _files_are_here(ctx: Ctx) -> Now | None:
    source = await project_source(ctx.session, ctx.project)
    if source is None:
        raise Cannot("no-project", "The project is gone.")
    if source.state == HERE and source.agent_connected and not source.elsewhere and not _begun(ctx):
        # A folder can be changed or deleted at any time, and a plan is made from what is in it now.
        ctx.kept["fresh"] = True
        return Now("do", "Reading the project as it is now.", Show(_page(ctx)), (Call("POST", f"{ctx.path}/source"),))
    if source.state == HERE:
        if source.elsewhere and ctx.word("after") == "yes":
            # Somebody has started it in the right folder. It has to read that one before anything is planned.
            ctx.kept["words"].pop("after")
            say = "Reading the project in its own folder."
            return Now("do", say, Show(_page(ctx)), (Call("POST", f"{ctx.path}/source"),))
        if source.elsewhere:
            raise Cannot(
                "agent-elsewhere",
                f"The agent on your computer works in {source.agent_folder}, and the project is in {source.folder}. Stop it and start it "
                f'for the right folder: `forgeops-agent run --workspace "{source.folder}"`.',
            )
        return None
    show = Show(_page(ctx))
    if source.state == APPROVAL:
        return Now("user", "Copying the project waits for your yes on the approvals page.", Show("/approvals"))
    if not source.agent_connected:
        raise Cannot("no-agent", source.for_people())
    if source.busy:
        return Now("wait", source.for_people().split(".")[0] + ".", show)
    if ctx.kept.get("read_asked") and (nothing := nothing_there(source)) is not None:
        raise nothing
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
        Show(
            ctx.part("environments"), (Spot("label:Name", name), Spot("label:Kind", kind), Spot("text:Add environment"))
        ),
        (Call("POST", f"{ctx.path}/environments", body),),
    )


async def _the_plan(ctx: Ctx, wanted: Sequence[str]) -> PlanState | Now:
    if ctx.kept.get("plan_id"):
        plan = await load_plan(ctx.session, plan_id=uuid.UUID(ctx.kept["plan_id"]))
        if plan is not None and plan.project_id == ctx.project:
            return plan
    wish = ctx.arg("wish")
    if not wish and ctx.arg("plan") != "new":
        latest = next(iter(await list_plans(ctx.session, project_id=ctx.project, limit=1)), None)
        if latest is not None and await _still_good(ctx, latest, wanted):
            ctx.kept["plan_id"] = str(latest.id)
            return latest
    said = _in_their_words(ctx, wanted, wish)
    body = {"mode": "manual" if by_steps(ctx) else "automatic", "wish": said}
    say = "Planning the deployment."
    show = _plan_page(ctx, "open:Step by step" if by_steps(ctx) else "open:Automatic", "testid:start-plan")
    return Now("do", say, show, (Call("POST", f"{ctx.path}/plans", body, {"id": "plan_id"}),))


def _in_their_words(ctx: Ctx, wanted: Sequence[str], wish: str) -> str:
    """What the plan is made from: their own sentence, and what was understood of it, so that neither gets lost."""
    lines: list[str] = [f"Deploy it to {in_words(wanted)}."] if wanted else []
    if "github" in wanted and ctx.arg("repository"):
        lines.append(f"On GitHub it is the {_visibility(ctx)} repository '{ctx.arg('repository')}'.")
    lines += [wish] if wish else []
    if ctx.said and ctx.said.strip() not in wish:
        lines.append(f"In my own words: {ctx.said.strip()[:3000]}")
    return "\n".join(lines)


def _visibility(ctx: Ctx) -> str:
    return "public" if ctx.arg("visibility").lower() == "public" else "private"


async def _still_good(ctx: Ctx, plan: PlanState, wanted: Sequence[str]) -> bool:
    """A finished plan for exactly the wished places is not made a second time. Each plan costs four questions to the model."""
    if not plan.reached("chosen") or not plan.delivery or not await is_for_this_code(ctx.session, plan):
        return False
    goes_to = {place.id for step in plan.delivery if (place := place_of(step.kind)) is not None}
    # A place that was left out for a good reason would be left out again.
    said_why = {
        one for one in wanted for left in plan.left_out if BY_ID[one].option.search(f"{left.what} {left.because}")
    }
    return not wanted or goes_to == set(wanted) - (said_why - goes_to)


#: Where the page says what the engineer is thinking about.
_THINKING: Final = "testid:engineer-working"


def _plan_page(ctx: Ctx, *spots: str) -> Show:
    return Show(_page(ctx), tuple(Spot(at) for at in spots))


def _next_of_the_plan(ctx: Ctx, plan: PlanState, wanted: Sequence[str]) -> Now | None:
    """What the plan needs before it can be carried out. None when it is ready."""
    path, show = f"/plans/{plan.id}", _plan_page(ctx, _THINKING)
    if plan.at_work:
        return Now("wait", _DOING.get(str(plan.working), "I am working on the plan."), show)
    if plan.stage == "created":
        return Now("do", "Reading the whole project.", show, (Call("STREAM", f"{path}/consult"),))
    if plan.stage == "consulted":
        answers = _answers(plan, wanted)
        # What is pressed is what was said, one answer after another, and not "take whatever is recommended".
        body = {"answers": answers, "decide_for_me": True}
        decide = Show(_page(ctx), _pressed(plan, answers))
        chosen = Show(_page(ctx), decide.spots[:-1])
        ask = f"These are the answers I chose from what you said. You see them ticked on the page.\n\n{_answers_in_words(plan, answers)}"
        if (look := _look_first(ctx, "answers", ask, chosen, mine="Answer the questions on this page.")) is not None:
            return look
        return Now(
            "do", "Giving the answers that follow from what you said.", decide, (Call("PUT", f"{path}/answers", body),)
        )
    if plan.stage == "answered":
        return Now("do", "Working out which files it needs.", show, (Call("STREAM", f"{path}/files"),))
    if plan.stage == "proposed":
        done = _plan_page(ctx, "testid:files-done")
        ask = f"These are the files it needs.\n\n{_files_in_words(plan)}"
        first = _plan_page(ctx, *(f"testid:file-{file.path}" for file in plan.files[:4]))
        if (look := _look_first(ctx, "files", ask, first, mine="Choose the files on this page.")) is not None:
            return look
        return Now("do", "Taking the files as proposed.", done, (Call("PUT", f"{path}/files", {"files": []}),))
    if plan.stage == "chosen" and any(file.include for file in plan.files):
        write = _plan_page(ctx, "testid:generate-prompt", _THINKING)
        return Now("do", "Writing down what each file has to do.", write, (Call("STREAM", f"{path}/prompt"),))
    return None


def _answers(plan: PlanState, wanted: Sequence[str]) -> dict[str, Any]:
    """Where it goes is what the user said. The other answers were already chosen from their words when it was asked."""
    for question in plan.questions:
        if question.topic != "target" or not wanted:
            continue
        chosen: list[str] = []
        left: list[str] = []
        for one in wanted:
            fits = [o for o in question.options if (place := place_of_option(o.label)) is not None and place.id == one]
            best = next((o for o in fits if o.id in question.recommended), fits[0] if fits else None)
            if best is not None:
                chosen.append(best.id)
            else:
                left.append(one)
        text = f"Also to {in_words(left)}." if left else ""
        return {question.id: {"choice": chosen, **({"text": text} if text else {})}}
    return {}


def _answers_in_words(plan: PlanState, answers: Mapping[str, Any]) -> str:
    given = fill_recommended(plan.questions, {key: Answer.model_validate(value) for key, value in answers.items()})
    said = []
    for question in applicable_questions(plan.questions, given):
        if question.id not in given:
            continue
        labels = [option.label for option in question.options if option.id in given[question.id].choice]
        if text := given[question.id].text.strip():
            labels.append(text)
        if labels:
            said.append(f"- {question.ask.rstrip('?')}? **{', '.join(labels)}**")
    return "\n".join(said)


def _files_in_words(plan: PlanState) -> str:
    return "\n".join(f"- `{file.path}`: {file.purpose}" for file in plan.files if file.include or file.needed)


async def _the_files(ctx: Ctx, plan: PlanState) -> Now | None:
    """Step by step the files are written first, looked at, and put into the project. None when they are there."""
    if not any(file.include for file in plan.files):
        return None
    if plan.stage != "generated":
        ask = "What each file has to do is written down on this page, and it can be changed there. Shall I write the files?"
        show = _plan_page(ctx, "testid:prompt-text")
        if (look := _look_first(ctx, "prompt", ask, show)) is not None:
            return look
        write = _plan_page(ctx, "testid:prompt-done", "testid:write-files")
        return Now("do", "Writing the files.", write, (Call("STREAM", "/generation/runs", {"plan_id": str(plan.id)}),))
    change = await ctx.one(
        "SELECT id, status, version FROM change_sets WHERE generation_run_id = :r ORDER BY created_at DESC LIMIT 1",
        r=plan.generation_run_id,
    )
    if change is None or change.status == "applied":
        return None
    show = _plan_page(ctx, "testid:place-files")
    if change.status in {"pending_approval", "approved"}:
        names = ", ".join(file.path for file in plan.files if file.include)
        ask = f"The files are written and checked: {names}. You can read them on this page. Shall I put them into your project?"
        # Here the yes is theirs, also when the rest is to go by itself: it changes files on their computer.
        if ctx.word("step:place") != _GO:
            return _look_first(ctx, "place", ask, _plan_page(ctx, "testid:file-text"))
        path, body = (
            (f"/approvals/{change.id}/approve", {"comment": None, "expected_version": change.version})
            if change.status == "pending_approval"
            else (f"/approvals/{change.id}/deliver", None)
        )
        return Now("do", "Putting the files into your project.", show, (Call("POST", path, body),))
    if change.status in {"validating", "applying"}:
        return Now("wait", "The agent is putting the files into your project.", show)
    raise Cannot("files-not-placed", f"The files could not be put into the project: the change is {change.status}.")


def _pressed(plan: PlanState, answers: Mapping[str, Any]) -> tuple[Spot, ...]:
    given = fill_recommended(plan.questions, {key: Answer.model_validate(value) for key, value in answers.items()})
    spots = [
        Spot(f"pick:option-{question.id}-{choice}")
        for question in applicable_questions(plan.questions, given)
        if question.id in given
        for choice in given[question.id].choice
    ]
    return (*spots, Spot("testid:answers-done"))


def _what_cannot_go(ctx: Ctx, plan: PlanState, wanted: Sequence[str]) -> Now | None:
    """A place the plan leaves out is told before anything is started, and nobody finds out by looking for it later."""
    missing = missing_places(wanted, {step.kind for step in plan.delivery})
    if not missing or ctx.word("without") == "yes":
        return None
    why = " ".join(
        f"{place.name}: {next((left.because for left in plan.left_out if place.option.search(f'{left.what} {left.because}')), 'the plan has no step for it.')}"
        for place in missing
    )
    rest = in_words([one for one in wanted if one not in {place.id for place in missing}])
    if not rest:
        raise Cannot("impossible", why)
    return Now(
        "ask",
        f"This project cannot go to {in_words([place.id for place in missing])}. {why} The rest works: {rest}. Shall I go on without it?",
        choices=(("yes", "Go on without it"), ("stop", "Stop")),
        key="without",
    )


async def _begin(ctx: Ctx, plan: PlanState, environment: Any, wanted: Sequence[str] = ()) -> Now:
    if plan.problem and plan.stage != "generated" and not plan.delivery:
        raise Cannot("plan-failed", plan.problem)
    without = [one for one in str(ctx.kept.get("without") or "").split(",") if one]
    if (
        one := next((p for p in PLACES if ctx.word(f"place:{p.id}") == "without" and p.id not in without), None)
    ) is not None:
        without = [*without, one.id]
        ctx.kept["without"] = ",".join(without)
    # A place that is in the plan and that nobody named is not delivered to, whoever planned it.
    extra = {p.id for s in plan.delivery if (p := place_of(s.kind)) is not None and wanted and p.id not in wanted}
    without = [*without, *sorted(extra - set(without))]
    steps = [s for s in plan.delivery if (place := place_of(s.kind)) is None or place.id not in without]
    verdict = await check_plan(ctx.session, plan=plan, steps=steps, environment_id=environment.id, user_id=ctx.user_id)
    for one_obstacle in verdict.obstacles:
        if (choice := _on_with_the_others(ctx, steps, one_obstacle)) is not None:
            return choice
        known = one_obstacle.code.startswith("no-") or one_obstacle.code in {"old-agent", "aws-sign-in"}
        raise Cannot(one_obstacle.code if known else "impossible", one_obstacle.text())
    kinds = {step.kind for step in steps}
    if not kinds - {"manual"}:
        raise Cannot("impossible", "This plan has no step that ForgeOps can carry out. Plan it for another place.")
    # Step by step one is started after the other. What is done stays done when the rest is to go by itself.
    done = [int(one) for one in ctx.kept.get("done_steps") or []]
    left = [
        (at, one) for at, one in enumerate(plan.delivery) if one in steps and one.kind != "manual" and at not in done
    ]
    only: int | None = None
    if by_steps(ctx) or done:
        if not left:
            return Now("done", _all_of_it(ctx), Show(f"{ctx.path}/deploy?mode=manual"))
        only, next_one = left[0]
        ask = f"Next: {next_one.title}. {next_one.what_happens} Shall I start it?"
        if (look := _look_first(ctx, f"deliver-{only}", ask, _plan_page(ctx, f"testid:deliver-{only}"))) is not None:
            return look
        kinds = {next_one.kind}
    if (values := await _values(ctx, plan, environment)) is not None:
        return values
    project = await ctx.named_project("")
    body: dict[str, Any] = {
        "strategy": "plan",
        "plan_id": str(plan.id),
        "environment_id": str(environment.id),
        # The same key for the same attempt, so a lost answer does not start it twice.
        "idempotency_key": f"job-{ctx.job_id}-{ctx.step_id}-{int(ctx.kept.get('attempt', 0))}{'' if only is None else f'-{only}'}",
    }
    if only is not None:
        body["step"] = only
        ctx.kept["at_step"] = only
    elif without:
        body["without"] = without
    if "github" in kinds:
        body["github_config"] = _github(ctx, project)
    if "vercel" in kinds:
        body["vercel_config"] = {
            "project_name": _slug(project.name),
            # Vercel shows a trial version only to people who are signed in there. So it is the site itself, unless the
            # project has a place for the real one and this is not it.
            "production_deploy": environment.kind == "production" or not await _has_production(ctx),
        }
    runs = f"{ctx.path}/autonomous-deploy"
    calls = (Call("POST", runs, body, {"id": "run_id"}), Call("POST", f"{runs}/{{run_id}}/start"))
    ready = (
        _plan_page(ctx, "testid:prompt-done", "testid:start-automatic")
        if only is None
        else _plan_page(ctx, f"testid:run-step-{only}")
    )
    return Now("do", "Starting the deployment.", ready, calls)


def _one_more(ctx: Ctx, now: Now) -> bool:
    """After one step of "Step by step": notes what came of it, and goes on to the next. False when that was all of it."""
    if (at := ctx.kept.pop("at_step", None)) is None:
        return False
    ctx.kept["done_steps"] = [*(ctx.kept.get("done_steps") or []), at]
    ctx.kept["results"] = [*(ctx.kept.get("results") or []), now.say]
    ctx.kept.pop("run_id", None)
    return True


def _all_of_it(ctx: Ctx) -> str:
    return "All steps are done. " + " ".join(str(one) for one in ctx.kept.get("results") or [])


async def _has_production(ctx: Ctx) -> bool:
    return (
        await ctx.one("SELECT 1 FROM environments WHERE project_id = :p AND kind = 'production'", p=ctx.project)
        is not None
    )


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "app"


#: Which place an obstacle is about. The others can go on without it.
_ABOUT: Final[Mapping[str, str]] = {
    "old-agent": "cloudflare",
    "no-cloudflare": "cloudflare",
    "no-vercel": "vercel",
    "no-github": "github",
    "closed-in-aws": "aws",
    "aws-sign-in": "aws",
}


def _on_with_the_others(ctx: Ctx, steps: Sequence[DeliveryStep], found: Obstacle) -> Now | None:
    """When one of several places is not ready, the user can put that right, or have the others done now."""
    about = _ABOUT.get(found.code, "")
    others = [p.id for s in steps if (p := place_of(s.kind)) is not None and p.id != about]
    if not about or not others or ctx.word(f"place:{about}") == "ready":
        ctx.kept.setdefault("words", {}).pop(f"place:{about}", None)
        return None
    name = in_words([about])
    return Now(
        "ask",
        f"{name} is not ready: {found.text()} {in_words(others)} can go on without it.",
        Show(found.path) if found.path else None,
        choices=(("without", f"Go on without {name}"), ("ready", "It is ready now"), ("stop", "Stop")),
        key=f"place:{about}",
    )


def _github(ctx: Ctx, project: Any) -> dict[str, Any]:
    """The repository they named, or the one the project came from."""
    named = re.sub(r"^https?://github\.com/|\.git$|/$", "", ctx.arg("repository"))
    known = re.search(r"github\.com[/:]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", project.repo_url or "")
    own = "/".join(map(repository_slug, named.split("/"))) or (known.group(1) if known else _slug(project.name))
    new = bool(named) or not known
    return {
        "repository_mode": "new" if new else "existing",
        "repository_visibility": _visibility(ctx),
        "branch_mode": "existing",
        "repository_name": own,
        "target_branch": "main" if new else None,
        "publishing_mode": "direct_push" if new else "pull_request",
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
    show = Show(page)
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
            "user",
            f"This makes something in your cloud account.{cost} Look at it, and say yes with the button on this page.",
            Show(page, (Spot("testid:agree-to-plan"),)),
        )
    waiting = await ctx.one(
        "SELECT c.id, EXISTS (SELECT 1 FROM deployments d WHERE d.change_set_id = c.id) AS delivers FROM change_sets c "
        "WHERE c.project_id = :p AND c.status = 'pending_approval' ORDER BY c.created_at DESC LIMIT 1",
        p=ctx.project,
    )
    if waiting is not None and waiting.delivers:
        # Its button is on the page of the run, so nobody has to leave what they are watching.
        return Now(
            "user",
            "This step needs your yes. Press the button on this page.",
            Show(page, (Spot("testid:confirm-step"),)),
        )
    if waiting is not None:
        return Now(
            "user",
            "This waits for a yes on the approvals page.",
            Show("/approvals", (Spot(f"testid:change-set-{waiting.id}"),)),
        )
    line = await ctx.one(
        "SELECT message FROM autonomous_deployment_logs WHERE run_id = :r ORDER BY log_seq DESC LIMIT 1", r=run_id
    )
    done = [one["place"] for one in await _places(ctx, run_id) if one["state"] in {"online", "sent"}]
    so_far = f"Done: {', '.join(done)}. " if done else ""
    return Now("wait", f"{so_far}{str(line.message)[:160] if line else 'It is starting.'}", show)


async def _where_it_is(ctx: Ctx, run_id: uuid.UUID) -> str:
    """Every place with its link, as the page of the run shows them."""
    places = await _places(ctx, run_id)
    links = [link for one in places for link in one["links"][:1]]
    if len(places) < 2 or not links:
        return f"It runs, and I have looked at it: [{links[0]['label']}]({links[0]['url']})." if links else "It runs."
    return f"It runs everywhere you wanted it, and I have looked at each place:\n{said_of_places(places)}"


async def _places(ctx: Ctx, run_id: uuid.UUID) -> list[Mapping[str, Any]]:
    run = await ctx.one("SELECT configuration FROM autonomous_deployments WHERE id = :r", r=run_id)
    stages = await ctx.rows(
        "SELECT stage_name, status, metadata AS stage_metadata, error_message FROM autonomous_deployment_stages WHERE run_id = :r "
        "ORDER BY position",
        r=run_id,
    )
    steps = ((run.configuration if run is not None else None) or {}).get("plan_steps") or []
    return places_of(steps, stages)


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
        "now.environment_id = d.environment_id AND now.delivery ->> 'kind' IS NOT DISTINCT FROM d.delivery ->> 'kind' "
        "AND now.manifests ->> 0 IS NOT DISTINCT FROM d.manifests ->> 0 WHERE d.id <> now.id AND d.created_at < now.created_at AND d.status = 'applied' "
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
    accounts = {BY_ID[one].account for one in places(args) if BY_ID[one].account}
    # Also for Vercel and GitHub: a run begins with the agent reading the project as it is at that moment.
    return frozenset({"project", "agent"} | accounts)


def _which_label(verb: str) -> Any:
    return lambda a: f"{verb} {repr(a['deployment']) if a.get('deployment') else 'what runs'}"


def _deploy_label(args: Mapping[str, str]) -> str:
    where = places(args)
    repository = f" (repository '{args['repository']}')" if "github" in where and args.get("repository") else ""
    way = ", step by step" if args.get("mode", "").lower().startswith("step") else ""
    return f"Deploy it{' to ' + in_words(where) if where else ''}{repository}{way}"


_NAMED: Final = {
    "deployment": "its title and environment as they stand in RIGHT NOW, or nothing when there is only one"
}

ABILITIES: Final = (
    Ability(
        "deploy",
        "plan, build and deliver the project to one or several places at once and wait until it answers. It reads the project first, makes the plan and the files, and "
        "repairs what fails. This is the one step for 'deploy it'",
        _deploy,
        {
            "where": "every place they named, separated by commas: "
            + ", ".join("this computer" if p.id == "computer" else p.id for p in PLACES)
            + "; or nothing when they did not say. All of them in ONE step",
            "repository": "for github: the name they want for the repository, exactly as they said it",
            "visibility": "for github: private or public",
            "environment": "its name, or nothing for the first one",
            "mode": "'step by step' when they want to see each step and say yes to it, 'automatic' when they want it to go by itself; "
            "nothing when they did not say, and then it is automatic",
            "wish": "what the user wants different, in their words, or nothing",
            "plan": "'new' to plan it anew; nothing uses a finished plan that fits",
            "missing_values": "'test values' when the user agreed to made-up ones",
        },
        care="yes",
        needs=_needs,
        label=_deploy_label,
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
