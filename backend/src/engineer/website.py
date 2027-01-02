# SPDX-License-Identifier: Apache-2.0
"""Every page of ForgeOps: what it is called, where it lies, and what somebody can do there.

The engineer works on these pages in front of the user, so it has to know them as well as the one who built them. Three lists
of them once stood in three places, and after the pages were built anew none of them was right. A test compares this one with
the menu of the website.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True, slots=True)
class Page:
    #: The word the engineer uses to open it.
    word: str
    #: `{project}` is the address of the project that is open, `{id}` its id, `{run}` the newest automatic run.
    path: str
    name: str
    about: str
    #: The entry of the menu it belongs to.
    area: str


PAGES: Final[tuple[Page, ...]] = (
    Page(
        "home",
        "/",
        "Dashboard",
        "the deployment that runs now with its steps, what waits for the user (waiting changes can be read and approved right there), every "
        "project with the places it runs at, and the deployments of the last 14 days",
        "Dashboard",
    ),
    Page(
        "deploy",
        "/deploy",
        "Deploy",
        "one sentence that says what goes where, with 'Step by step' or 'Automatic' beside it; below it the same without a sentence",
        "Deploy",
    ),
    Page(
        "plan",
        "{project}/deploy",
        "Deploy a project",
        "the plan of one project. At the top the switch between 'Step by step' and 'Automatic'. Then, one below the other: the score, the "
        "questions with their options, the files with what goes into each, the prompt, in 'Step by step' also the written files, and the delivery",
        "Deploy",
    ),
    Page(
        "deployments",
        "/deployments",
        "Deployments",
        "what runs in every environment of every project, its address and its costs, and the run that is on its way",
        "Deployments",
    ),
    Page(
        "run",
        "{run}",
        "An automatic run",
        "its line of steps with the places it goes to, the step it is at, the log, G1 to G8, all links, and the buttons Stop and Try again",
        "Deployments",
    ),
    Page(
        "incidents",
        "/incidents?project={id}",
        "Incidents",
        "what failed after it was deployed, the cause, and putting it right",
        "Deployments",
    ),
    Page("monitoring", "/monitoring", "Monitoring", "metrics of what runs, and what the AI costs", "Deployments"),
    Page(
        "projects",
        "/projects",
        "Projects",
        "all projects, the button 'Add a project' (from GitHub or from a folder), and in the menu of each project archiving and deleting",
        "Projects",
    ),
    Page(
        "project",
        "{project}",
        "One project",
        "its places and how fast each answers, its deployments, score, tags and activity. Its other parts are tabs: see below",
        "Projects",
    ),
    Page(
        "readiness",
        "/readiness?project={id}",
        "Readiness",
        "the score of a project with every check, and reading the project again",
        "Projects",
    ),
    Page(
        "vault",
        "/vault?project={id}",
        "Vault",
        "secrets of each environment: storing, replacing and deleting one",
        "Projects",
    ),
    Page(
        "approvals",
        "/approvals",
        "Approvals",
        "changes that wait for a yes or no, with every line that changes, and taking an applied change back",
        "Approvals",
    ),
    Page("settings", "/settings", "Settings", "what is set up and what is missing", "Settings"),
    Page("onboarding", "/onboarding", "Getting started", "the first seven steps of somebody new", "Settings"),
    Page("models", "/models", "AI models", "the key of the AI provider and its limits", "Settings"),
    Page(
        "pairing",
        "/pairing?project={id}",
        "Your computers",
        "the computers with an agent, a new pairing code and the one command that connects a computer",
        "Settings",
    ),
    Page(
        "integrations",
        "/settings/integrations",
        "Integrations",
        "the accounts at GitHub, Vercel, Cloudflare and AWS with their regions",
        "Settings",
    ),
    Page("policies", "/policies", "Policies", "rules for what may be changed, by whom and when", "Settings"),
    Page(
        "lessons",
        "/lessons",
        "Lessons",
        "what was learned from repairs that worked, and what could become a rule",
        "Settings",
    ),
    Page("analysis", "/analysis", "Plan analysis", "what an OpenTofu plan would change", "Settings"),
    Page("audit", "/audit", "Audit", "who did what, in a chain nobody can change", "Settings"),
)

#: The tabs of one project's page, by the word in the address: `{project}?part=…`.
PARTS: Final[Mapping[str, str]] = {
    "overview": "its deployments, score, tags and activity",
    "environments": "its environments, adding one, whether a person confirms deployments there, and its releases",
    "values": "its stored secrets",
    "files": "every set of files that was proposed for it, and what the agent has read",
    "deployments": "every place it was brought to (this computer, Vercel, Cloudflare Pages, AWS) with its address, and 'Take it "
    "down' for each",
    "computer": "its own containers and images in Docker with a button to remove them, Kubernetes on the user's computer, and the project's own tests, linters and build",
    "notifications": "messages, and who is told what",
}

BY_WORD: Final[Mapping[str, Page]] = {page.word: page for page in PAGES}


def the_website() -> str:
    """All of it, for the engineer."""
    areas: dict[str, list[Page]] = {}
    for page in PAGES:
        areas.setdefault(page.area, []).append(page)
    lines = [
        f"- {area}: " + "; ".join(f"**{page.name}** (`{page.word}`) {page.about}" for page in pages)
        for area, pages in areas.items()
    ]
    parts = "; ".join(f"{name}: {about}" for name, about in PARTS.items())
    return (
        "## THE WEBSITE, PAGE BY PAGE\n\nThe menu has six areas: "
        f"{', '.join(areas)}. The word in backticks opens a page with `open_page`.\n\n"
        + "\n".join(lines)
        + f"\n- The tabs of one project: {parts}.\n- The engineer's own panel opens beside every page, and a finder (Ctrl + K) leads to all of them."
    )


def address(page: Page, *, project: str, project_id: str) -> str:
    return page.path.replace("{project}", project).replace("{id}", project_id)


__all__ = ["BY_WORD", "PAGES", "PARTS", "Page", "address", "the_website"]
