# SPDX-License-Identifier: Apache-2.0
"""Rules, what is remembered, incidents, containers, checks and messages."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from ...core.tenancy import tenant_clause, tenant_params
from ..doing import AGENT, NOTHING, Ability, Call, Cannot, Ctx, Now, Show, Spot

_REASON: Final = "Asked for in the chat with the engineer"

# ─── rules ────────────────────────────────────────────────────────────────────


async def _write_rule(ctx: Ctx) -> Now:
    wish = ctx.arg("rule")
    show = Show("/policies", (Spot("testid:new-rule"),))
    if ctx.kept.get("kept"):
        return Now("done", f"The rule '{ctx.kept.get('name')}' holds from now on.", Show("/policies"))
    if not ctx.kept.get("rego"):
        if ctx.kept.get("did"):
            raise Cannot("no-such-rule", str(ctx.kept.get("cannot") or "That cannot be made a rule."))
        keep = {f"rule.{name}": name for name in ("name", "rego", "says", "cannot")}
        call = Call("STREAM", "/engineer/rule", {"wish": wish, "project_id": _id(ctx)}, keep)
        return Now("do", "Writing the rule and trying it on examples.", show, (call,))
    if await ctx.one("SELECT 1 FROM policies WHERE rego_rules = :r", r=ctx.kept["rego"]):
        ctx.kept["kept"] = True
        return Now("done", f"The rule '{ctx.kept.get('name')}' holds from now on.", Show("/policies"))
    body = {
        "name": str(ctx.kept.get("name") or wish)[:100],
        "description": str(ctx.kept.get("says") or wish)[:1000],
        "rego_rules": ctx.kept["rego"],
    }
    call = Call("POST", "/policies", body, {"id": "kept"})
    return Now("do", f"Keeping the rule '{body['name']}'.", show, (call,))


def _id(ctx: Ctx) -> str | None:
    return str(ctx.project_id) if ctx.project_id else None


async def _the_rule(ctx: Ctx) -> Any:
    clause = tenant_clause(ctx.tenant_id)
    found = await ctx.rows(
        f"SELECT id, name, enabled FROM policies WHERE {clause} AND rego_rules IS NOT NULL ORDER BY name",  # noqa: S608
        **tenant_params(ctx.tenant_id),
    )
    wanted = ctx.arg("rule").lower()
    same = [r for r in found if r.name.lower() == wanted] or [r for r in found if wanted in r.name.lower()]
    if len(same) != 1:
        listed = ", ".join(f"'{r.name}'" for r in same or found) or "none"
        raise Cannot("which-one", f"It is not clear which rule is meant. There are: {listed}.")
    return same[0]


async def _switch_rule(ctx: Ctx) -> Now:
    rule = await _the_rule(ctx)
    show = Show("/policies", (Spot(f"testid:rule-{rule.id}"),))
    if rule.enabled is ctx.on():
        return Now("done", f"The rule '{rule.name}' is {'on' if ctx.on() else 'off'}.", show)
    return Now("do", f"Switching '{rule.name}'.", show, (Call("PATCH", f"/policies/{rule.id}", {"enabled": ctx.on()}),))


async def _delete_rule(ctx: Ctx) -> Now:
    if ctx.kept.get("did"):
        return Now("done", f"The rule '{ctx.arg('rule')}' is deleted.", Show("/policies"))
    rule = await _the_rule(ctx)
    show = Show("/policies", (Spot(f"testid:delete-{rule.id}"),))
    return ctx.once(Call("DELETE", f"/policies/{rule.id}"), say=f"Deleting '{rule.name}'.", done="", show=show)


async def _publish_rules(ctx: Ctx) -> Now:
    show = Show("/policies", (Spot("testid:publish-bundle"),))
    call = Call("POST", "/policies/publish")
    return ctx.once(call, say="Sending ForgeOps' rules to the agents.", done="The agents have the rules.", show=show)


# ─── what is remembered ───────────────────────────────────────────────────────


async def _remember(ctx: Ctx) -> Now:
    statement = ctx.arg("what")[:1000]
    call = Call("POST", f"{ctx.path}/learning/preferences", {"scope": "general", "statement": statement})
    show = Show(f"{ctx.path}/deploy", (Spot("testid:remembered"),))
    return ctx.once(call, say="Keeping that in mind.", done="I will keep that in mind for this project.", show=show)


async def _forget(ctx: Ctx) -> Now:
    if ctx.kept.get("did"):
        return Now("done", "I have forgotten it.")
    wanted = ctx.arg("what").lower()
    rows = await ctx.rows("SELECT id, statement FROM learning_preferences WHERE project_id = :p", p=ctx.project)
    same = [r for r in rows if wanted in r.statement.lower() or r.statement.lower() in wanted]
    if len(same) != 1:
        listed = "; ".join(f"'{r.statement[:100]}'" for r in same or rows) or "nothing"
        raise Cannot("which-one", f"It is not clear what to forget. I remember: {listed}.")
    show = Show(f"{ctx.path}/deploy", (Spot("testid:remembered"),))
    return ctx.once(Call("DELETE", f"/learning/preferences/{same[0].id}"), say="Forgetting it.", done="", show=show)


async def _lesson(ctx: Ctx) -> Now:
    clause = tenant_clause(ctx.tenant_id)
    rows = await ctx.rows(f"SELECT id, rule, active FROM lessons WHERE {clause}", **tenant_params(ctx.tenant_id))  # noqa: S608
    wanted = ctx.arg("lesson").lower()
    same = [r for r in rows if wanted in r.rule.lower() or r.rule.lower() in wanted]
    if len(same) != 1:
        raise Cannot("which-one", "It is not clear which lesson is meant. They are on the page Lessons.")
    done = f"The lesson is {'used' if ctx.on() else 'not used any more'}."
    if same[0].active is ctx.on():
        return Now("done", done, Show("/lessons"))
    return Now(
        "do",
        "Switching the lesson.",
        Show("/lessons"),
        (Call("PATCH", f"/lessons/{same[0].id}", {"active": ctx.on()}),),
    )


# ─── incidents ────────────────────────────────────────────────────────────────


async def _the_incident(ctx: Ctx) -> Any:
    rows = await ctx.rows(
        "SELECT id, title FROM incidents WHERE project_id = :p AND (resolved_at IS NULL OR id::text = :k) ORDER BY last_seen_at DESC",
        p=ctx.project,
        k=str(ctx.kept.get("incident") or ""),
    )
    wanted = ctx.arg("incident").lower()
    row = next((r for r in rows if str(r.id) == ctx.kept.get("incident")), None) or next(
        (r for r in rows if not wanted or wanted in r.title.lower()), None
    )
    if row is None:
        raise Cannot("no-incident", "No incident is open that could be meant.")
    ctx.kept["incident"] = str(row.id)
    return row


async def _heal(ctx: Ctx) -> Now:
    incident, environment = await _the_incident(ctx), await ctx.environment()
    show = Show(f"/incidents?project={ctx.project}")
    call = Call("POST", f"/incidents/{incident.id}/heal", {"environment": environment.name})
    done = "The remedy is under way. What came of it stands at the incident."
    return await ctx.carried_out(call, say=f"Putting right: {incident.title}.", done=done, show=show, again=False)


async def _resolve(ctx: Ctx) -> Now:
    incident = await _the_incident(ctx)
    call = Call("POST", f"/incidents/{incident.id}/resolve")
    show = Show(f"/incidents?project={ctx.project}")
    return ctx.once(call, say="Closing the incident.", done=f"'{incident.title}' is closed.", show=show)


async def _postmortem(ctx: Ctx) -> Now:
    incident = await _the_incident(ctx)
    call = Call("POST", f"/incidents/{incident.id}/postmortem")
    show = Show(f"/incidents?project={ctx.project}")
    return ctx.once(call, say="Writing down what happened.", done="The report stands at the incident.", show=show)


# ─── the computer ─────────────────────────────────────────────────────────────


async def _checks(ctx: Ctx) -> Now:
    kind = ctx.arg("kind").lower()
    if kind not in {"tests", "lint", "build", "migrations"}:
        raise Cannot("incomplete", "There are: tests, lint, build, migrations.")
    call = Call("POST", f"{ctx.path}/devtools/run", {"kind": kind, "reason": _REASON})
    return await ctx.carried_out(
        call,
        say=f"Running the project's {kind}.",
        done=f"The project's {kind} ran through.",
        output=True,
        show=Show(ctx.part("computer"), (Spot("id:devtools-heading"),)),
        again=False,
    )


async def _container(ctx: Ctx) -> Now:
    name, action = ctx.arg("container"), ctx.arg("action").lower()
    if action not in {"start", "stop", "restart", "remove"}:
        raise Cannot("incomplete", "A container can be started, stopped, restarted or removed.")
    call = Call(
        "POST", f"{ctx.path}/docker/containers/actions", {"container": name, "action": action, "reason": _REASON}
    )
    show = Show(ctx.part("computer"), (Spot("id:docker-heading"),))
    return await ctx.carried_out(
        call, say=f"{name}: {action}.", done=f"{name}: {action} is done.", show=show, again=action != "remove"
    )


async def _workload(ctx: Ctx) -> Now:
    action = ctx.arg("action").lower()
    if action not in {"scale", "restart", "rollback"}:
        raise Cannot("incomplete", "A workload can be scaled, restarted or rolled back.")
    body: dict[str, Any] = {
        "action": action,
        "kind": ctx.arg("kind").lower() or "deployment",
        "name": ctx.arg("name"),
        "namespace": ctx.arg("namespace") or "default",
        "reason": _REASON,
    }
    if action == "scale":
        if not ctx.arg("replicas").isdigit():
            raise Cannot("incomplete", "Say how many copies there should be.")
        body["replicas"] = int(ctx.arg("replicas"))
    call = Call("POST", f"{ctx.path}/kubernetes/workloads/actions", body)
    show = Show(ctx.part("computer"), (Spot("id:kubernetes-heading"),))
    return await ctx.carried_out(
        call, say=f"{body['name']}: {action}.", done=f"{body['name']}: {action} is done.", show=show, again=False
    )


# ─── messages ─────────────────────────────────────────────────────────────────

_KINDS: Final = ("deploy_completed", "deploy_failed", "policy_violated", "approval_required", "self_healed")


async def _notify(ctx: Ctx) -> Now:
    wanted = ctx.arg("kind").lower().replace(" ", "_")
    kinds = _KINDS if wanted in {"", "all", "everything"} else tuple(k for k in _KINDS if k == wanted)
    if not kinds:
        raise Cannot("incomplete", f"There are messages about: {', '.join(_KINDS)}.")
    calls = tuple(
        Call("PUT", f"{ctx.path}/notifications/preferences", {"channel": "in_app", "kind": kind, "enabled": ctx.on()})
        for kind in kinds
    )
    done = f"ForgeOps {'tells' if ctx.on() else 'no longer tells'} you about: {', '.join(k.replace('_', ' ') for k in kinds)}."
    show = Show(ctx.part("notifications"), (Spot("testid:notification-preferences"),))
    return ctx.once(*calls, say="Changing the messages.", done=done, show=show)


async def _read_all(ctx: Ctx) -> Now:
    rows = await ctx.rows(
        "SELECT id FROM notifications WHERE project_id = :p AND read_at IS NULL ORDER BY created_at DESC LIMIT 50",
        p=ctx.project,
    )
    if not rows:
        return Now("done", "All messages are read.")
    calls = tuple(Call("POST", f"{ctx.path}/notifications/{row.id}/read") for row in rows)
    return Now(
        "do", "Marking the messages as read.", Show(ctx.part("notifications"), (Spot("testid:bell-toggle"),)), calls
    )


def _switched(args: Mapping[str, str], what: str) -> str:
    return f"Switch {what} {'off' if args.get('on', '').lower() in {'off', 'no', 'false'} else 'on'}"


ABILITIES: Final = (
    Ability(
        "write_rule",
        "write a rule for what may be changed and when, such as 'nobody deploys to production on a Friday', try it, and keep it",
        _write_rule,
        {"rule": "what it should do, in the user's words"},
        ("rule",),
        care="yes",
        needs=NOTHING,
        label=lambda a: f"Make the rule: {a.get('rule')}",
    ),
    Ability(
        "switch_rule",
        "switch one of the user's own rules on or off",
        _switch_rule,
        {"rule": "its name", "on": "on or off"},
        ("rule", "on"),
        needs=NOTHING,
        careful=lambda a: "alone" if a.get("on", "").lower() in {"off", "no", "false"} else "yes",
        label=lambda a: _switched(a, f"the rule '{a.get('rule')}'"),
        means="What it held back is then allowed.",
    ),
    Ability(
        "delete_rule",
        "delete one of the user's own rules",
        _delete_rule,
        {"rule": "its name"},
        ("rule",),
        care="alone",
        needs=NOTHING,
        label=lambda a: f"Delete the rule '{a.get('rule')}'",
        means="What it held back is then allowed.",
    ),
    Ability(
        "publish_rules",
        "send ForgeOps' own rules to the agents once more",
        _publish_rules,
        care="yes",
        needs=NOTHING,
        label=lambda _: "Send the rules to the agents",
    ),
    Ability(
        "remember",
        "keep something in mind for this project from now on",
        _remember,
        {"what": "one sentence"},
        ("what",),
        label=lambda a: f"Remember: {a.get('what')}",
    ),
    Ability(
        "forget",
        "forget something that was remembered for this project",
        _forget,
        {"what": "what it is about"},
        ("what",),
        care="yes",
        label=lambda a: f"Forget: {a.get('what')}",
    ),
    Ability(
        "switch_lesson",
        "use a lesson from earlier repairs, or stop using it",
        _lesson,
        {"lesson": "words from it", "on": "on or off"},
        ("lesson", "on"),
        care="yes",
        needs=NOTHING,
        label=lambda a: _switched(a, "the lesson"),
    ),
    Ability(
        "heal_incident",
        "carry out the remedy for an incident",
        _heal,
        {"incident": "words from its title, or nothing for the newest", "environment": "its name"},
        care="yes",
        needs=AGENT,
        label=lambda _: "Put the incident right",
    ),
    Ability(
        "close_incident",
        "say that an incident is over",
        _resolve,
        {"incident": "words from its title, or nothing for the newest"},
        care="yes",
        label=lambda _: "Close the incident",
    ),
    Ability(
        "write_postmortem",
        "write down what happened in an incident, why, and what follows from it",
        _postmortem,
        {"incident": "words from its title, or nothing for the newest"},
        label=lambda _: "Write the report of the incident",
    ),
    Ability(
        "run_checks",
        "run the project's own tests, linter, build or migrations on the user's computer",
        _checks,
        {"kind": "tests, lint, build or migrations"},
        ("kind",),
        care="yes",
        needs=AGENT,
        label=lambda a: f"Run the project's {a.get('kind')}",
    ),
    Ability(
        "container",
        "start, stop, restart or remove one container on the user's computer",
        _container,
        {"container": "its name", "action": "start, stop, restart or remove"},
        ("container", "action"),
        needs=AGENT,
        careful=lambda a: "alone" if a.get("action", "").lower() == "remove" else "yes",
        label=lambda a: f"{str(a.get('action')).capitalize()} the container {a.get('container')}",
        means="The container is gone, with everything that is stored only in it.",
    ),
    Ability(
        "workload",
        "scale, restart or roll back a workload in the Kubernetes cluster",
        _workload,
        {
            "name": "its name",
            "namespace": "its namespace",
            "kind": "deployment, statefulset or daemonset",
            "action": "scale, restart or rollback",
            "replicas": "for scale: how many",
        },
        ("name", "action"),
        care="yes",
        needs=AGENT,
        label=lambda a: f"{str(a.get('action')).capitalize()} {a.get('name')} in the cluster",
    ),
    Ability(
        "notify",
        "have ForgeOps tell the user about something, or not any more",
        _notify,
        {"kind": "one of: " + ", ".join(_KINDS) + ", or all", "on": "on or off"},
        label=lambda a: _switched(a, "messages"),
    ),
    Ability("read_messages", "mark all messages as read", _read_all, label=lambda _: "Mark the messages as read"),
)
