# SPDX-License-Identifier: Apache-2.0
"""Values a project needs when it runs. A real secret is typed by the user and seen by nobody else."""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection, Mapping
from typing import Any, Final

from ...core.plan_contract import steps_that_can_run
from ...core.plan_store import PlanState, list_plans
from ..acting import placeholder
from ..doing import VAULT, Ability, Call, Cannot, Ctx, Now, Show, Spot

_KEY: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
_SECRET: Final = re.compile(r"SECRET|PASS|TOKEN|KEY|CREDENTIAL|PRIVATE|SALT|DSN|DATABASE_URL|_URI$|AUTH", re.I)


async def stored_values(ctx: Ctx, environment: Any) -> set[str]:
    """The names that have a value for this environment, in the vault or as a variable."""
    rows = await ctx.rows(
        "SELECT key FROM secrets WHERE project_id = :p AND environment = :v UNION "
        "SELECT v.key FROM environment_variables v WHERE v.environment_id = CAST(:e AS uuid)",
        p=ctx.project,
        v=VAULT.get(environment.kind, "dev") if environment else "dev",
        e=environment.id if environment else None,
    )
    return {str(row.key) for row in rows}


def wanted_values(plan: PlanState | None) -> list[str]:
    """The values this plan needs from the user."""
    if plan is None:
        return []
    steps = steps_that_can_run(plan.delivery, plan.files)
    return list(dict.fromkeys(name for step in steps for name in step.settings.environment))


def missing_values(plan: PlanState | None, stored: Collection[str]) -> list[str]:
    return [name for name in wanted_values(plan) if name not in stored]


def store_placeholders(project_id: uuid.UUID, vault: str, names: Collection[str]) -> tuple[Call, ...]:
    return tuple(
        Call(
            "POST",
            "/secrets",
            {"project_id": str(project_id), "environment": vault, "key": name, "value": placeholder(name)},
        )
        for name in names
    )


#: What a value looks like while it is typed. The value itself is shown nowhere.
_DOTS: Final = "\u2022" * 12


def in_the_vault(ctx: Ctx, vault: str, names: Collection[str], *, press: bool = True) -> Show:
    spots: list[Spot] = [Spot("id:secret-environment", vault)]
    for at, name in enumerate(names):
        spots.append(Spot("id:secret-key", name))
        # With many of them the values are only shown for the first ones, or it would take longer than it does.
        if press and at < 3:
            spots.append(Spot("id:secret-value", _DOTS))
    return Show(f"/vault?project={ctx.project}", (*spots, *((Spot("testid:create-secret"),) if press else ())))


async def _placeholders(ctx: Ctx) -> Now:
    environment = await ctx.environment(needed=False)
    vault = VAULT.get(environment.kind, "dev") if environment else "dev"
    plan = next(iter(await list_plans(ctx.session, project_id=ctx.project, limit=1)), None)
    stored = await stored_values(ctx, environment)
    names = ctx.names("names") or wanted_values(plan)
    if wrong := [name for name in names if not _KEY.fullmatch(name)]:
        raise Cannot("incomplete", f"'{wrong[0]}' is no name for a value.")
    if not names:
        return Now("done", "The project needs no values that are not there.", Show(f"/vault?project={ctx.project}"))
    # What is stored may be real, so a made-up value never takes its place.
    if open_ := [name for name in names if name not in stored]:
        ctx.kept["filled"] = sorted({*ctx.kept.get("filled", []), *open_})
        say = f"Filling in test values for {', '.join(open_)}."
        return Now("do", say, in_the_vault(ctx, vault, open_), store_placeholders(ctx.project, vault, open_))
    filled = ctx.kept.get("filled") or []
    said = (
        f"Test values for {', '.join(filled)} are in the vault ({vault}). What needs the real service behind them works once you "
        "replace them."
        if filled
        else f"{', '.join(names)} had a value already, and I left it."
    )
    return Now("done", said, in_the_vault(ctx, vault, (), press=False))


async def _enter(ctx: Ctx) -> Now:
    environment = await ctx.environment(needed=False)
    vault = VAULT.get(environment.kind, "dev") if environment else "dev"
    names = ctx.names("names")
    when = {
        str(row.key): row
        for row in await ctx.rows(
            "SELECT key, updated_at >= CAST(CAST(:b AS text) AS timestamptz) AS fresh FROM secrets "
            "WHERE project_id = :p AND environment = :v",
            p=ctx.project,
            v=vault,
            b=ctx.began,
        )
    }
    # Somebody who asks for a value that is there wants another one, so only what is stored from now on counts.
    first = ctx.kept.setdefault("there", sorted(name for name in names if name in when and not when[name].fresh))
    open_ = [name for name in names if name not in when or (name in first and not when[name].fresh)]
    if not open_:
        return Now("done", f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} in the vault ({vault}).")
    say = f"Type the value of {open_[0]} into this field and press 'Store secret'. I do not see it." + (
        f" Then: {', '.join(open_[1:])}." if open_[1:] else ""
    )
    return Now("user", say, in_the_vault(ctx, vault, open_[:1], press=False))


async def _variable(ctx: Ctx) -> Now:
    name, value = ctx.arg("name"), ctx.arg("value")
    if not _KEY.fullmatch(name):
        raise Cannot("incomplete", f"'{name}' is no name for a variable.")
    if _SECRET.search(name) or "[REDACTED" in value.upper():
        raise Cannot("a-secret", f"{name} looks like a secret, so you type it into the vault yourself.")
    environment = await ctx.environment()
    call = Call("PUT", f"{ctx.path}/environments/{environment.id}/variables", {"key": name, "value": value})
    show = Show(ctx.part("environments"), (Spot(f"testid:environment-{environment.name}"),))
    return ctx.once(call, say=f"Setting {name}.", done=f"{name} is {value} in '{environment.name}'.", show=show)


async def _delete_value(ctx: Ctx) -> Now:
    name = ctx.arg("name")
    environment = await ctx.environment(needed=False)
    vault = VAULT.get(environment.kind, "dev") if environment else "dev"
    row = await ctx.one(
        "SELECT id FROM secrets WHERE project_id = :p AND environment = :v AND key = :k", p=ctx.project, v=vault, k=name
    )
    show = Show(f"/vault?project={ctx.project}")
    if row is None:
        if ctx.kept.get("did"):
            return Now("done", f"{name} is deleted from the vault ({vault}).", show)
        raise Cannot("no-such-value", f"There is no {name} in the vault ({vault}).")
    return Now("do", f"Deleting {name}.", show, (Call("DELETE", f"/secrets/{row.id}"),))


def _list(args: Mapping[str, str]) -> str:
    return args.get("names") or "everything that is missing"


ABILITIES: Final = (
    Ability(
        "store_placeholders",
        "write made-up test values into the vault for values that are missing, when the user asks for dummy, test or placeholder "
        "values. The application starts with them; what needs the service behind a key does not work until the real one is there",
        _placeholders,
        {"names": "the names, separated by commas, or nothing for all that the plan needs", "environment": "its name"},
        label=lambda a: f"Fill in test values for {_list(a)}",
    ),
    Ability(
        "enter_values",
        "have the user type real keys or passwords into the vault. The field is opened for them and the job waits",
        _enter,
        {"names": "the names, separated by commas", "environment": "its name"},
        ("names",),
        label=lambda a: f"You enter {_list(a)}",
    ),
    Ability(
        "set_variable",
        "set a variable that is no secret, such as a port, a mode or a public address",
        _variable,
        {"name": "its name", "value": "what the user said", "environment": "its name"},
        ("name", "value"),
        care="yes",
        label=lambda a: f"Set {a.get('name')} to {a.get('value')}",
    ),
    Ability(
        "delete_value",
        "delete a value from the vault",
        _delete_value,
        {"name": "its name", "environment": "its name"},
        ("name",),
        care="alone",
        label=lambda a: f"Delete {a.get('name')} from the vault",
        means="Nobody can read it back, and what runs without it may stop at its next start.",
    ),
)
