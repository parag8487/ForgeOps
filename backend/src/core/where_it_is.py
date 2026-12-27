# SPDX-License-Identifier: Apache-2.0
"""Every place a run delivers to, with how far it is there and the links to it, from the first second on.

A project can go to several places in one run. Each of them is a line of its own: the user sees one come online while
another is still being built.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from .places import place_of

STAGE_GITHUB_RELEASE: Final = "github_release"
STAGE_VERCEL_DEPLOY: Final = "vercel_deploy"
#: One stage for each step the agent carries out, with the step's number in the plan.
DELIVERY_STAGE_PREFIX: Final = "deliver_"


def runs_by_itself(step: Mapping[str, Any]) -> bool:
    """Whether a run carries this step out: not one for the user's hands, none of its files is switched off, and it is not
    another step than the one that was asked for."""
    return step.get("kind") != "manual" and not step.get("missing") and not step.get("not_asked")


def is_a_delivery(stage_name: str) -> bool:
    return stage_name in {STAGE_GITHUB_RELEASE, STAGE_VERCEL_DEPLOY} or stage_name.startswith(DELIVERY_STAGE_PREFIX)


#: What a stage's state means for a place.
_STATES: Final[Mapping[str, str]] = {
    "pending": "waiting",
    "waiting": "waiting",
    "running": "working",
    "cancelling": "working",
    "succeeded": "online",
    "failed": "failed",
    "cancelled": "stopped",
    "rolled_back": "stopped",
    "skipped": "skipped",
}


def stage_of(step: Mapping[str, Any], number: int) -> str:
    """The stage of a run that carries a step of its plan out."""
    kind = str(step.get("kind"))
    return {"github": STAGE_GITHUB_RELEASE, "vercel": STAGE_VERCEL_DEPLOY}.get(kind, f"{DELIVERY_STAGE_PREFIX}{number}")


def places_of(steps: Sequence[Mapping[str, Any]], stages: Sequence[Any]) -> list[dict[str, Any]]:
    by_name = {str(stage.stage_name): stage for stage in stages}
    found = []
    for number, step in enumerate(steps, start=1):
        name = stage_of(step, number)
        stage = by_name.get(name)
        if stage is None or not runs_by_itself(step):
            continue
        place = place_of(str(step.get("kind")))
        known = dict(getattr(stage, "stage_metadata", None) or {})
        state = _STATES.get(str(stage.status), "waiting")
        found.append(
            {
                "stage": name,
                "kind": step.get("kind"),
                "place": place.name if place is not None else str(step.get("kind")),
                "title": step.get("title") or "",
                "state": "sent" if state == "online" and step.get("kind") == "github" else state,
                "links": _links(str(step.get("kind")), known, state),
                "error": (getattr(stage, "error_message", None) or "")[:600] if state == "failed" else "",
            }
        )
    return found


def _links(kind: str, known: Mapping[str, Any], state: str) -> list[dict[str, str]]:
    """The addresses of a place, the one people want first. What is not there yet is not shown as if it were."""
    links: list[tuple[str, Any]] = []
    if kind == "github":
        repository = known.get("repository")
        links += [
            (str(repository), f"https://github.com/{repository}" if repository and state == "online" else None),
            ("Pull request", known.get("pr_url")),
            ("Commit", None if known.get("pr_url") else known.get("commit_url")),
        ]
    elif kind == "vercel":
        alias = known.get("alias")
        address = f"https://{alias}" if alias and not str(alias).startswith("http") else alias
        if state == "online":
            links.append(
                (
                    "",
                    known.get("vercel_verified_url")
                    or known.get("verified_url")
                    or address
                    or known.get("deployment_url"),
                )
            )
        links.append(("Build log", known.get("inspector_url")))
    else:
        live = known.get("live") if isinstance(known.get("live"), Mapping) else {}
        report = known.get("report") if isinstance(known.get("report"), Mapping) else {}
        address = known.get("address") or report.get("address") or (live or {}).get("address")
        if state == "online":
            links.append(("", address))
    seen: set[str] = set()
    shown = []
    for label, url in links:
        if isinstance(url, str) and url.startswith("http") and url not in seen:
            seen.add(url)
            shown.append(
                {"label": label or url.removeprefix("https://").removeprefix("http://").rstrip("/"), "url": url}
            )
    return shown


def in_words(places: Sequence[Mapping[str, Any]]) -> str:
    """The end of a run in a sentence for each place, for its summary and for the engineer."""
    lines = []
    for one in places:
        first = next((link for link in one["links"] if link["label"] != "Build log"), None)
        at = f": [{first['label']}]({first['url']})" if first else ""
        if one["state"] in {"online", "sent"}:
            lines.append(f"- {one['place']}{at or ': done'}")
        elif one["state"] == "failed":
            lines.append(
                f"- {one['place']}: did not work. {one['error'].splitlines()[0][:300] if one['error'] else ''}".rstrip()
            )
        elif one["state"] == "skipped":
            lines.append(f"- {one['place']}: not tried")
    return "\n".join(lines)
