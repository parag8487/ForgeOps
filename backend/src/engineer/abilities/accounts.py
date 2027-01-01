# SPDX-License-Identifier: Apache-2.0
"""Accounts elsewhere: GitHub, Vercel, Cloudflare, AWS, and the AI provider. The user signs in, never the engineer."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from ...core.tenancy import tenant_clause, tenant_params
from ..doing import AGENT, NOTHING, PROJECT, Ability, Call, Cannot, Ctx, Now, Show, Spot


@dataclass(frozen=True, slots=True)
class _Place:
    name: str
    page: str
    spot: str
    how: str
    #: Forgetting it, when a page can do that with one call.
    forget: str = ""


_PLACES: Final[Mapping[str, _Place]] = {
    "github": _Place(
        "GitHub",
        "/settings/integrations",
        "testid:github-token-input",
        "Connect GitHub here: paste a token, or sign in with GitHub.",
        "/integrations/github",
    ),
    "vercel": _Place(
        "Vercel",
        "/settings/integrations",
        "testid:vercel-token-input",
        "Paste a token from vercel.com/account/tokens here.",
        "/integrations/vercel",
    ),
    "cloudflare": _Place(
        "Cloudflare",
        "/settings/integrations",
        "testid:cloudflare-token",
        "Paste a token with the permission 'Cloudflare Pages, Edit' here.",
        "/integrations/cloudflare",
    ),
    "aws": _Place("AWS", "/settings/integrations", "testid:add-aws-account", "Connect your AWS account here."),
    "gemini": _Place("Google Gemini", "/models", "testid:cred-input-google", "Paste your Gemini key here."),
}


def _place(ctx: Ctx) -> tuple[str, _Place]:
    which = ctx.arg("account").lower().replace("google ", "").replace("google", "gemini")
    which = which.replace("amazon web services", "aws").replace("cloudflare pages", "cloudflare")
    if which not in _PLACES:
        raise Cannot(
            "no-such-account", f"ForgeOps connects {', '.join(p.name for p in _PLACES.values())}, not '{which}'."
        )
    return which, _PLACES[which]


async def connected(ctx: Ctx, which: str) -> bool:
    if which == "aws":
        clause = tenant_clause(ctx.tenant_id)
        query = f"SELECT 1 FROM cloud_accounts WHERE account IS NOT NULL AND {clause} LIMIT 1"  # noqa: S608
        return await ctx.one(query, **tenant_params(ctx.tenant_id)) is not None
    if which == "github":
        return await ctx.one("SELECT 1 FROM github_account_links WHERE user_id = :u", u=ctx.user_id) is not None
    ref = "google" if which == "gemini" else f"{which}:{ctx.user_id}"
    return await ctx.one("SELECT 1 FROM provider_credentials WHERE key_ref = :r", r=ref) is not None


async def _connect(ctx: Ctx) -> Now:
    which, place = _place(ctx)
    if await connected(ctx, which):
        return Now("done", f"{place.name} is connected.")
    say = f"{place.how} I do not see it, and go on when it is connected."
    return Now("user", say, Show(place.page, (Spot(place.spot),)))


async def _disconnect(ctx: Ctx) -> Now:
    which, place = _place(ctx)
    if not place.forget:
        return Now(
            "done", f"{place.name} is disconnected on this page.", Show(place.page), link=(place.page, "Open it")
        )
    if not await connected(ctx, which):
        return Now("done", f"{place.name} is not connected any more.", Show(place.page))
    call = Call("DELETE", place.forget)
    return Now("do", f"Disconnecting {place.name}.", Show(place.page, (Spot(f"testid:{which}-disconnect"),)), (call,))


async def _aws_accounts(ctx: Ctx) -> list[Any]:
    clause = tenant_clause(ctx.tenant_id)
    return list(
        await ctx.rows(
            f"SELECT id, name, region FROM cloud_accounts WHERE account IS NOT NULL AND {clause} ORDER BY created_at",  # noqa: S608
            **tenant_params(ctx.tenant_id),
        )
    )


async def _the_account(ctx: Ctx) -> Any:
    found = await _aws_accounts(ctx)
    wanted = ctx.arg("account").lower()
    if not found:
        raise Cannot("no-aws", "No AWS account is connected.")
    return next((a for a in found if a.name.lower() == wanted), found[0])


async def _look(ctx: Ctx) -> Now:
    account = await _the_account(ctx)
    call = Call("POST", f"{ctx.path}/cloud/accounts/{account.id}/look")
    show = Show("/settings/integrations", (Spot("testid:aws-accounts"),))
    if ctx.kept.get("did"):
        row = await ctx.one(
            "SELECT problem, seen_at >= CAST(CAST(:b AS text) AS timestamptz) AS fresh, seen -> 'may_not' AS refused "
            "FROM cloud_accounts WHERE id = :a",
            a=account.id,
            b=ctx.began,
        )
        if row and row.problem and row.fresh:
            raise Cannot("aws-sign-in", str(row.problem))
        if row and row.fresh:
            closed = f" AWS still refuses: {', '.join(row.refused)}." if row.refused else " Everything is open."
            return Now("done", f"I looked at '{account.name}'.{closed}", show)
        return Now("wait", f"The agent looks at '{account.name}'.", show)
    return Now("do", f"Looking at '{account.name}'.", show, (call,))


async def _put_in_aws(ctx: Ctx) -> Now:
    account, environment = await _the_account(ctx), await ctx.environment()
    region = ctx.arg("region") or account.region
    call = Call("PUT", f"{ctx.path}/cloud/places/{environment.id}", {"account_id": str(account.id), "region": region})
    show = Show(ctx.part("environments"), (Spot(f"testid:environment-{environment.name}"),))
    done = f"'{environment.name}' runs in {region} of '{account.name}'."
    return ctx.once(call, say=f"Putting '{environment.name}' in AWS.", done=done, show=show)


async def _opentofu(ctx: Ctx) -> Now:
    call = Call("POST", f"{ctx.path}/cloud/computer/opentofu")
    return await ctx.carried_out(call, say="Installing OpenTofu for the agent.", done="OpenTofu is there.")


async def _new_repository(ctx: Ctx) -> Now:
    name = ctx.arg("name")
    body = {"name": name, "private": ctx.arg("visibility").lower() != "public"}
    call = Call("POST", "/integrations/github/repositories", body)
    return ctx.once(
        call, say=f"Making the repository {name}.", done=f"The repository {name} is on GitHub.", again=False
    )


def _account_is(args: Mapping[str, str]) -> str:
    return args.get("account") or "the account"


ABILITIES: Final = (
    Ability(
        "connect_account",
        "have the user connect an account; the right field is opened for them and the job waits",
        _connect,
        {"account": "GitHub, Vercel, Cloudflare, AWS or Gemini"},
        ("account",),
        needs=NOTHING,
        label=lambda a: f"You connect {_account_is(a)}",
    ),
    Ability(
        "disconnect_account",
        "make ForgeOps forget an account",
        _disconnect,
        {"account": "GitHub, Vercel, Cloudflare or AWS"},
        ("account",),
        care="alone",
        needs=NOTHING,
        label=lambda a: f"Disconnect {_account_is(a)}",
        means="ForgeOps can then no longer look at, change or take down what it has put there.",
    ),
    Ability(
        "look_at_aws",
        "ask AWS again what the connected account may do and what is in it",
        _look,
        {"account": "its name in ForgeOps, or nothing"},
        needs=lambda _: AGENT(_) | {"aws"},
        label=lambda _: "Look at the AWS account",
    ),
    Ability(
        "place_in_aws",
        "say in which AWS account and region an environment runs",
        _put_in_aws,
        {"environment": "its name", "region": "such as eu-central-1", "account": "its name in ForgeOps, or nothing"},
        care="yes",
        needs=lambda _: PROJECT(_) | {"aws"},
        label=lambda a: f"Put '{a.get('environment') or 'the environment'}' in AWS{' ' + a['region'] if a.get('region') else ''}",
    ),
    Ability(
        "install_opentofu",
        "install OpenTofu for the agent, which building in AWS needs",
        _opentofu,
        care="yes",
        needs=AGENT,
        label=lambda _: "Install OpenTofu",
    ),
    Ability(
        "make_repository",
        "make a new, empty repository on GitHub",
        _new_repository,
        {"name": "its name", "visibility": "private or public"},
        ("name",),
        care="yes",
        needs=lambda _: frozenset({"github"}),
        label=lambda a: f"Make the repository '{a.get('name')}' ({a.get('visibility') or 'private'})",
    ),
)

__all__ = ["ABILITIES", "connected"]
