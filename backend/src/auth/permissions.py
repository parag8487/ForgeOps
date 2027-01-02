# SPDX-License-Identifier: Apache-2.0
"""What a role may do. Cerbos decides, and this says what each request is about.

A viewer looks, a developer works, and an administrator also decides about rules, keys, agents and the end of a project. The
policies are in `policies/cerbos`. Every request that changes something is asked about once, before its handler runs. One
that is missing here is refused, so a new route cannot be forgotten.

That a project belongs to the caller's organisation is another question, and each route answers it itself.
"""

from __future__ import annotations

import re
from typing import Annotated, Final, NamedTuple

from fastapi import Depends, Request

from ..core.errors import forbidden_problem
from .cerbos import CerbosResource
from .dependencies import require_permission, require_principal
from .principal import Principal

_READS: Final = frozenset({"GET", "HEAD", "OPTIONS"})


class Asked(NamedTuple):
    kind: str
    action: str


#: It concerns nobody but the person who asks, or it changes nothing: a question to the engineer, a rule that is only tried,
#: one's own favourites and one's own GitHub account.
ANYBODY: Final = Asked("", "")
#: The route asks for the administrator itself (`require_role`).
CHECKED_THERE: Final = ANYBODY

_CREATE: Final = {"POST": "create", "PUT": "update", "PATCH": "update", "DELETE": "delete"}
_WORK: Final = Asked("change_set", "create")
_PROJECT: Final = Asked("project", "update")

#: The first line that fits counts. `*` is one part of the address, and `**` everything that follows.
_TABLE: Final[tuple[tuple[str, Asked | str], ...]] = (
    # what a deployment is made of, and everything that is done with one
    ("/projects/*/deployments/*/apply", Asked("change_set", "approve")),
    ("/projects/*/deployments/**", _WORK),
    ("/projects/*/deployments", _WORK),
    ("/projects/*/autonomous-deploy/**", _WORK),
    ("/projects/*/autonomous-deploy", _WORK),
    ("/projects/*/releases/**", _WORK),
    ("/projects/*/pipelines/**", _WORK),
    ("/projects/*/docker/**", _WORK),
    ("/projects/*/kubernetes/**", _WORK),
    ("/projects/*/argocd/**", _WORK),
    ("/projects/*/devtools/**", _WORK),
    ("/projects/*/clone", _WORK),
    ("/projects/*/repository", _WORK),
    ("/projects/*/source", _WORK),
    ("/projects/*/plans", _WORK),
    ("/projects/*/fix", _WORK),
    ("/projects/*/improve", _WORK),
    ("/plans/**", _WORK),
    ("/generation/**", _WORK),
    ("/incidents/*/heal/**", _WORK),
    ("/incidents/*/heal", _WORK),
    ("/commands/execute", _WORK),
    ("/approvals/*/approve", Asked("change_set", "approve")),
    ("/approvals/*/reject", Asked("change_set", "reject")),
    ("/approvals/*/revert", Asked("change_set", "revert")),
    ("/approvals/*/deliver", Asked("change_set", "apply")),
    # one's own
    ("/projects/*/favourite", ANYBODY),
    ("/projects/*/notifications/**", ANYBODY),
    ("/projects/*/knowledge/ask", ANYBODY),
    ("/integrations/**", ANYBODY),
    ("/engineer/**", ANYBODY),
    ("/commands/interpret", ANYBODY),
    ("/monitoring/query", ANYBODY),
    ("/analysis/plan", ANYBODY),
    ("/policies/try", ANYBODY),
    # projects, with their environments, values, accounts and what was learned about them
    ("/projects", "project"),
    ("/projects/from-github", Asked("project", "create")),
    ("/projects/import/github", Asked("project", "create")),
    ("/projects/*", "project"),
    ("/projects/**", _PROJECT),
    ("/analysis/codebase/**", _PROJECT),
    ("/cloud/**", _PROJECT),
    ("/learning/**", _PROJECT),
    ("/lessons/*/rule", Asked("policy", "update")),
    ("/lessons/*", _PROJECT),
    ("/incidents/**", _PROJECT),
    # the rest
    ("/secrets/**", "secret"),
    ("/secrets", "secret"),
    ("/policies/publish", Asked("policy", "update")),
    ("/policies/**", "policy"),
    ("/policies", "policy"),
    ("/agents/pairing-codes", Asked("agent_device", "pair")),
    ("/agents/*", Asked("agent_device", "revoke")),
    ("/ai/**", CHECKED_THERE),
)


def _pattern(shape: str) -> re.Pattern[str]:
    inner = re.escape(shape).replace(r"/\*\*", "/.+").replace(r"\*", "[^/]+")
    return re.compile(f"{inner}/?")


_RULES: Final = tuple((_pattern(shape), asked) for shape, asked in _TABLE)


def what_it_is_about(method: str, path: str) -> Asked | None:
    """Which question a request puts to Cerbos. None when nobody has said, which is a refusal."""
    for fits, asked in _RULES:
        if fits.fullmatch(path):
            return Asked(asked, _CREATE[method]) if isinstance(asked, str) else asked
    return None


async def may_do_it(request: Request, principal: Annotated[Principal, Depends(require_principal)]) -> None:
    """For every router: whoever changes something has a role that may."""
    if request.method in _READS:
        return
    asked = what_it_is_about(request.method, request.url.path.removeprefix("/api/v1"))
    if asked is None:
        raise forbidden_problem()
    if asked is ANYBODY:
        return
    myself = str(principal.user_id)
    await require_permission(
        request,
        principal,
        resource=CerbosResource(
            kind=asked.kind,
            id=request.url.path,
            # Everybody in an organisation works on all of its projects. Whether somebody else has to agree to a change is
            # said by the organisation's own rules (`require_second_person`), and not by a role.
            attr={"member_ids": [myself], "self_approval_allowed": True},
        ),
        action=asked.action,
    )
