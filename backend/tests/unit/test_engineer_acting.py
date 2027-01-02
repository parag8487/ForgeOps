# SPDX-License-Identifier: Apache-2.0
"""What the engineer can do, how its words become steps, and what is done about an error that is known."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest
from src.core.repository_names import speaks_of_github
from src.engineer.acting import AsItIsWritten, block_of, is_unreadable, placeholder, visible_part
from src.engineer.catalogue import (
    CATALOGUE,
    NOT_DONE,
    asks_instead_of_guessing,
    draft_of,
    goes_further,
    held_against,
    how_to_act,
    meant_by_name,
    stays_with_their_projects,
    step,
    taken_from_github,
    way_said,
    with_what_it_needs,
    without_made_up_folders,
)
from src.engineer.right_now import HOW_IT_WORKS
from src.engineer.solving import NewStep, Rescue, Word, known_remedy, rescue_problems
from src.engineer.website import PAGES, PARTS

ROOT = Path(__file__).resolve().parents[3]


def _said(*steps: object, text: str = "I am filling them in.", asked: bool = True) -> str:
    return f"{text}\n\n```do\n{json.dumps({'goal': 'x', 'asked': asked, 'steps': steps})}\n```"


def test_the_block_is_never_shown_however_the_answer_arrives() -> None:
    whole = _said({"do": "read_project", "asked": True}, text="Reading it again. Use `forgeops-agent run` later.")
    for seed in range(50):
        cut, at, written, shown = random.Random(seed), 0, AsItIsWritten(), ""
        while at < len(whole):
            size = cut.randint(1, 7)
            shown += written.feed(whole[at : at + size])
            at += size
        assert shown.rstrip() == visible_part(whole) == "Reading it again. Use `forgeops-agent run` later."
    code = "Run this:\n```powershell\nforgeops-agent run\n```\nThat is all."
    written = AsItIsWritten()
    assert "".join(written.feed(c) for c in code) == code, "an ordinary code block stays"


@pytest.mark.parametrize(
    ("name", "like"),
    [
        ("NEXT_PUBLIC_SITE_URL", "http://localhost:3000"),
        ("DATABASE_URL", "postgresql://"),
        ("GMAIL_APP_PASSWORD", "placeholder-gmail-app-password"),
        ("ABLY_KEY", "placeholder.placeholder:"),
        ("PORT", "3000"),
    ],
)
def test_a_placeholder_has_the_form_that_is_expected(name: str, like: str) -> None:
    assert placeholder(name).startswith(like)


def test_a_secret_nobody_hands_out_is_random_and_long() -> None:
    assert len(placeholder("SESSION_SECRET")) >= 32 and placeholder("SESSION_SECRET") != placeholder("SESSION_SECRET")


def test_words_become_steps_and_nothing_is_guessed() -> None:
    wanted = block_of(
        _said({"do": "deploy", "with": {"where": "Vercel", "nonsense": "x"}}, {"do": "delete_everything"})
    )
    assert wanted is not None
    draft = draft_of(wanted)
    [one] = draft.steps
    assert one["label"] == "Deploy it to Vercel" and one["args"] == {"where": "Vercel"} and one["care"] == "yes"
    assert draft.asked is True and draft.wrong == ["there is nothing called 'delete_everything'"]
    assert draft_of({"steps": [{"do": "add_environment"}]}).wrong == ["'add_environment' needs name"]
    assert block_of("no block at all") is None and block_of("```do\nnot json\n```") is None


def test_the_engineer_is_told_everything_it_can_do() -> None:
    told = how_to_act("Their projects: 'Shop'.")
    assert all(f"- {name}: " in told for name in CATALOGUE) and "Their projects: 'Shop'." in told
    assert "never send them to a page" in told


def test_what_deletes_or_unlocks_always_gets_a_press_of_its_own() -> None:
    for name, ability in CATALOGUE.items():
        if re.match(r"delete|remove|take_down|disconnect", name):
            assert ability.care == "alone", name
        if ability.care == "alone" or ability.careful:
            assert ability.means, f"{name} has to say what it means"
    assert step("confirm_deployments", {"environment": "live", "on": "off"})["care"] == "alone"
    assert step("confirm_deployments", {"environment": "live", "on": "on"})["care"] == "free"
    assert step("switch_rule", {"rule": "x", "on": "off"})["care"] == "alone"
    assert step("container", {"container": "db", "action": "remove"})["care"] == "alone"


def test_what_a_step_needs_is_put_before_it_once() -> None:
    steps = [step("add_project", {"repository": "me/shop"}), step("deploy", {"where": "Cloudflare"}), step("restart")]
    names = [(s["do"], s["args"].get("account")) for s in with_what_it_needs(steps, {"project", "agent"})]
    assert names == [
        ("connect_account", "GitHub"),
        ("add_project", None),
        ("connect_account", "Cloudflare"),
        # The computer is connected to the project from before, and not to the new one.
        ("connect_agent", None),
        ("deploy", None),
        ("restart", None),
    ]
    # Also for Vercel, because a run begins with the agent reading the project.
    vercel = with_what_it_needs([step("deploy", {"where": "vercel"})], {"project", "vercel"})
    assert [s["do"] for s in vercel] == ["connect_agent", "deploy"]


def test_dummy_values_for_a_deployment_are_filled_in_when_it_is_known_which() -> None:
    draft = draft_of({"steps": [{"do": "store_placeholders"}, {"do": "deploy", "with": {"where": "this computer"}}]})
    assert [(s["do"], s["args"]) for s in draft.steps] == [
        ("deploy", {"where": "this computer", "missing_values": "test values"})
    ]
    named = draft_of({"steps": [{"do": "store_placeholders", "with": {"names": "A_KEY"}}, {"do": "deploy"}]})
    assert [s["do"] for s in named.steps] == ["store_placeholders", "deploy"], (
        "names that were said are filled in at once"
    )


ASKED = r"""get the project code review platform from github and in this dir C:\Users\me\Downloads\New folder\fs as workspace
and deploy it to vercel and docker container on my pc also push to github as a private repo named test-code-review-122
also deploy to cloudflare"""
BESIDE = [r"C:\Users\me\Downloads\New folder/Code_review_platform"]


def test_every_place_that_was_said_is_in_the_one_step_that_deploys() -> None:
    steps = [
        step("add_project", {"repository": "me/crp", "folder": r"C:\Users\me\Downloads\New folder\fs"}),
        step("deploy", {"where": "vercel", "repository": "test-code-review-122", "visibility": "private"}),
        step("deploy", {"where": "cloudflare", "missing_values": "test values"}),
    ]
    assert held_against(ASKED, steps, BESIDE) == []
    assert steps[0]["label"] == r"Get me/crp from GitHub into C:\Users\me\Downloads\New folder\fs"
    [deploy] = steps[1:]
    assert deploy["args"] == {
        "where": "this computer, vercel, cloudflare, github",
        "repository": "test-code-review-122",
        "visibility": "private",
        "missing_values": "test values",
    }


def test_the_names_and_values_that_were_said_are_in_the_step() -> None:
    forgot = [step("deploy", {"where": "vercel"})]
    held_against(ASKED + "\nadd the needed secrets as dummy secretts", forgot)
    assert forgot[0]["args"] == {
        "where": "this computer, vercel, cloudflare, github",
        "repository": "test-code-review-122",
        "missing_values": "test values",
    }
    assert "test-code-review-122" in forgot[0]["label"]
    public = [step("deploy", {"where": "github", "repository": "mine"})]
    held_against("push it to a public repo called other", public)
    assert public[0]["args"]["repository"] == "mine" and public[0]["args"]["visibility"] == "public"
    plain = [step("deploy", {"where": "vercel"})]
    held_against("deploy my secret project to vercel", plain)
    assert plain[0]["args"] == {"where": "vercel"}


def test_a_folder_that_was_said_and_that_no_step_uses_goes_back() -> None:
    old = [step("use_project", {"project": "Code_review_platform"}), step("deploy", {"where": "vercel"})]
    assert "named the folder" in held_against(ASKED, old, BESIDE)[0], (
        "a project beside that folder is not the one in it"
    )
    there = [step("use_project", {"project": "Code_review_platform"})]
    assert (
        held_against(r"deploy the one in C:\Users\me\Downloads\New folder\Code_review_platform please", there, BESIDE)
        == []
    )
    inside = [step("add_project", {"folder": r"C:\work\shop"})]
    assert held_against(r"it is in C:\work", inside) == [] and held_against("deploy it and/or restart it", old) == []
    apart = [step("deploy", {"where": "vercel", "environment": "test"}), step("deploy", {"environment": "live"})]
    held_against("to vercel, first test and then live", apart)
    assert len(apart) == 2, "two environments are two deployments"


def test_every_change_forgeops_can_make_is_in_the_catalogue_or_has_a_reason_not_to_be() -> None:
    paths = json.loads((ROOT / "docs/openapi.json").read_text(encoding="utf-8"))["paths"]
    source = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "backend/src/engineer/abilities").glob("*.py"))
    called = {
        re.sub(r"\{[^}]*\}", "{}", c) for c in re.findall(r'"(?:STREAM|POST|PUT|PATCH|DELETE)",\s*f?"([^"]+)"', source)
    }
    # Paths that are put together from a page's own address.
    called |= {
        "{}/deployments/{}/take-down", "{}/deployments/{}/actions", "{}/autonomous-deploy", "{}/autonomous-deploy/{}/start",
        "{}/autonomous-deploy/{}/retry", "{}/autonomous-deploy/{}/cancel", "{}/tags", "{}/tags/{}", "/integrations/github",
        "/integrations/vercel", "/integrations/cloudflare", "/plans/{}/consult", "/plans/{}/answers", "/plans/{}/files",
        "/plans/{}/prompt", "/projects/{}/favourite",
    }  # fmt: skip
    forgotten = []
    for path, methods in paths.items():
        if not set(methods) - {"get"} or any(
            path.startswith(known) if known.endswith("/") else path == known for known in NOT_DONE
        ):
            continue
        plain = re.sub(r"\{[^}]*\}", "{}", path).removeprefix("/api/v1")
        if plain not in called and re.sub(r"^/projects/\{\}", "{}", plain) not in called:
            forgotten.append(path)
    assert not forgotten, f"give each an ability, or a reason in NOT_DONE: {forgotten}"


def test_every_place_the_hand_points_at_is_on_the_website() -> None:
    pages = "".join(
        p.read_text(encoding="utf-8")
        for folder in ("app", "features", "components")
        for p in (ROOT / "frontend" / folder).rglob("*.tsx")
    )
    spots = set()
    for p in (ROOT / "backend/src/engineer/abilities").glob("*.py"):
        spots |= set(re.findall(r'"((?:testid|id|text|label|open|now):[^"]+)"', p.read_text(encoding="utf-8")))
    assert len(spots) > 30
    missing = []
    for spot in spots:
        kind, name = spot.split(":", 1)
        begins = name.split("{", 1)[0]
        fits = {
            "testid": begins in pages
            or name.removeprefix("copy-") in pages
            or f"{name.rsplit('-', 1)[0]}-${{" in pages,
            "id": f'id="{begins}' in pages or f'id: "{begins}' in pages,
            "text": re.search(rf"[>\"\s]{re.escape(name)}[<\"\s]", pages) is not None,
            "now": name in pages,
            "open": name in pages,
            "label": re.search(rf">\s*{re.escape(name)}\s*<", pages) is not None,
        }[kind]
        if not fits:
            missing.append(spot)
    assert not missing, f"not on any page: {missing}"


def _parts_of_the_project_page() -> dict[str, str]:
    """What is written in each part of a project's page. Only the open part is on the screen."""
    page = (ROOT / "frontend/app/(shell)/projects/[projectId]/page.tsx").read_text(encoding="utf-8")
    written = [p.read_text(encoding="utf-8") for p in (ROOT / "frontend/features").rglob("*.tsx")]
    parts = {}
    for name, block in re.findall(r'part\.id === "(\w+)" \? (.*?): null\}', page, re.DOTALL):
        shown = set(re.findall(r"<([A-Z]\w+)", block))
        parts[name] = "".join(w for w in written if any(f"export function {one}(" in w for one in shown))
    parts["overview"] += page
    return parts


def test_the_hand_opens_the_part_of_a_project_where_its_place_is() -> None:
    """The page of a project was divided into parts, and the engineer went on pointing at what no longer stood there."""
    parts = _parts_of_the_project_page()
    assert {"overview", "environments", "computer", "notifications"} <= parts.keys()
    looked_at, lost = 0, []
    for p in (ROOT / "backend/src/engineer/abilities").glob("*.py"):
        for body in re.split(r"\n(?=async def |def )", p.read_text(encoding="utf-8")):
            opened = set(re.findall(r'ctx\.part\("(\w+)"\)', body))
            if re.search(r"Show\(ctx\.path[,)]", body):
                opened.add("overview")
            if not opened:
                continue
            assert opened <= parts.keys(), f"no such part: {opened - parts.keys()}"
            there = "".join(parts[one] for one in opened)
            for kind, name in re.findall(r'Spot\(f?"(testid|id|label|text):([^"{]+)', body):
                looked_at += 1
                if name not in there:
                    lost.append(f"{body.split('(')[0].split()[-1]}: {kind}:{name}")
    assert looked_at > 10
    assert not lost, f"not in the part that is opened: {lost}"


# ─── errors ───────────────────────────────────────────────────────────────────


def _failed(*tries: tuple[str, str], name: str = "deploy", **args: str) -> dict[str, Any]:
    return step(name, args) | {"tries": [{"code": code, "error": "x", "remedy": remedy} for code, remedy in tries]}


def test_known_errors_are_put_right_without_a_model() -> None:
    first = known_remedy(_failed(), "no-agent", "The agent is not connected.")
    assert first is not None and first.name == "before" and first.steps[0]["do"] == "connect_agent"
    account = known_remedy(_failed(), "github-link-absent", "x")
    assert account is not None and account.steps[0]["args"] == {"account": "GitHub"}
    waits, tries = [], []
    while (busy := known_remedy(_failed(*tries), "dependency-unavailable", "x")) is not None:
        waits.append(busy.seconds)
        tries.append(("dependency-unavailable", "wait"))
    assert waits == [4, 12, 30], "longer each time, and then it is thought about"
    again = known_remedy(_failed(), "environment-invalid", "it exists", 409)
    assert again is not None and again.name == "again"
    assert known_remedy(_failed(("environment-invalid", "again")), "environment-invalid", "it exists", 409) is None
    assert known_remedy(_failed(), "run-failed", "npm ci failed") is None


def test_a_no_is_a_no_and_an_empty_account_is_said() -> None:
    refused = known_remedy(_failed(), "policy-denied", "Nobody deploys on a Friday.")
    assert refused is not None and refused.name == "stop" and "Friday" in refused.say
    empty = known_remedy(_failed(), "generation-unavailable", "429 RESOURCE_EXHAUSTED: quota for today")
    assert empty is not None and empty.name == "stop" and "tomorrow" in empty.say


def _rescue(*steps: tuple[str, dict[str, str]], **more: Any) -> Rescue:
    made = [NewStep(do=do, words=[Word(name=k, value=v) for k, v in words.items()]) for do, words in steps]
    return Rescue(cause="because of x", say="I do it differently.", solvable=True, steps=made, **more)


def test_an_error_is_never_solved_by_deleting_or_by_doing_the_same_again_and_again() -> None:
    failed = _failed(("run-failed", "thinking"), where="vercel")
    assert rescue_problems(_rescue(("deploy", {"where": "vercel", "wish": "use node 22"})), failed, [failed]) == []
    assert "never done to get rid" in rescue_problems(_rescue(("take_down", {}), ("deploy", {})), failed, [failed])[0]
    assert rescue_problems(_rescue(("deploy", {"where": "vercel"})), failed, [failed]) == [], "once more is all right"
    twice = _failed(("run-failed", "thinking"), ("run-failed", "thinking"), where="vercel")
    assert "do something different" in rescue_problems(_rescue(("deploy", {"where": "vercel"})), twice, [twice])[0]
    hopeless = Rescue(cause="the card was refused", say="AWS wants a payment.", solvable=False)
    assert rescue_problems(hopeless, failed, [failed]) == ["`left_for_the_user` is empty although it is not solvable"]


def test_another_place_than_the_agreed_one_is_asked_about() -> None:
    agreed = [step("deploy", {"where": "aws"})]
    assert goes_further([step("deploy", {"where": "aws", "wish": "smaller"})], agreed) == []
    assert goes_further([step("store_placeholders"), step("deploy", {"where": "vercel"})], agreed)


# ─── what the owner said on 2 January 2027 ────────────────────────────────────

WANTED = (
    "I want to deploy my portfolio named projject from githubrepo deployed on my docker vercel, and deploy it to AWS and, and "
    "deploy it to Cloudflare Pages,, and push it to GitHub as private repo named testing on portfolio\n"
    r"also in my pc at this path C:\Users\me\Downloads\New folder"
)
THEIRS = ["me/testing-on-portfolio", "me/Portfolio", "me/shop", "me/shop-old"]
NEW_FOLDER = r"C:\Users\me\Downloads\New folder"


def test_a_project_on_github_is_taken_from_there_and_not_made_of_an_empty_folder() -> None:
    """The model had heard "named projject" and a folder, and made an empty project of that name in it."""
    steps = [
        step("add_project", {"name": "projject", "folder": NEW_FOLDER}),
        step("deploy", {"where": "vercel", "repository": "testing", "visibility": "private"}),
    ]
    assert taken_from_github(WANTED, steps, THEIRS) is True
    assert held_against(WANTED, steps) == []
    assert [one["label"] for one in steps] == [
        f"Get me/Portfolio from GitHub into {NEW_FOLDER}",
        "Deploy it to this computer, with Docker, Vercel, Cloudflare Pages, GitHub and AWS (repository 'testing-on-portfolio')",
    ]


def test_a_correction_is_read_together_with_what_it_corrects() -> None:
    """The model had answered it with a new repository, and with a deployment of the folder that was empty."""
    steps = [
        step("make_repository", {"name": "testing on portfolio", "visibility": "private"}),
        step("deploy", {"where": "this computer, vercel, cloudflare, github, aws", "repository": "Portfolio"}),
    ]
    both = f"{WANTED}\nthe repo is oo github named Portfolio"
    assert taken_from_github(both, steps, THEIRS, empty_folder=NEW_FOLDER) is True
    assert held_against(both, steps) == []
    assert [one["do"] for one in steps] == ["add_project", "deploy"], "the deployment makes the repository itself"
    assert steps[0]["args"] == {"repository": "me/Portfolio", "folder": NEW_FOLDER}
    assert steps[1]["args"]["repository"] == "testing-on-portfolio", "not the one the project comes from"


def test_when_it_is_not_certain_which_repository_they_choose_and_nothing_else_is_touched() -> None:
    def after(sentence: str, *steps: Any, here: str = "") -> list[dict[str, Any]]:
        made = list(steps)
        taken_from_github(sentence, made, THEIRS, here=here)
        return made

    [add, _] = after("deploy the weather station from my github to vercel", step("deploy", {"where": "vercel"}))
    assert add["kept"]["repositories"] == THEIRS and add["kept"]["some_fit"] is False
    # It is right already, it is the project that is open, or GitHub is only where it goes.
    right = step("add_project", {"repository": "me/shop"})
    assert after("get the shop from github", right) == [right]
    assert len(after("deploy the portfolio from github", step("deploy"), here="me/portfolio")) == 1
    assert len(after("push it to github", step("deploy", {"where": "github"}))) == 1
    assert len(after("get the shop from github", step("use_project", {"project": "shop"}), step("deploy"))) == 2
    # A folder ends where the sentence goes on.
    [with_folder, _] = after(r"clone portfolio from github into C:\work\my shop and deploy it", step("deploy"))
    assert with_folder["args"] == {"repository": "me/Portfolio", "folder": r"C:\work\my shop"}


@pytest.mark.parametrize(
    ("said", "way"),
    [
        ("deploy it to vercel step by step", "step by step"),
        ("do it step-by-step so I can see each one", "step by step"),
        ("deploy it in automatic mode", "automatic"),
        ("just do it all by yourself", "automatic"),
        ("automatic, not step by step", "automatic"),
        ("deploy it to vercel", ""),
        ("explain step by step and automatic", ""),
    ],
)
def test_the_way_they_want_to_go_is_heard(said: str, way: str) -> None:
    assert way_said(said) == way
    deploy = [step("deploy", {"where": "vercel"})]
    held_against(said, deploy)
    assert deploy[0]["args"].get("mode", "") == way


def test_looking_once_more_is_no_answer_to_an_error_that_came_before() -> None:
    """It read the same empty folder three times."""
    empty = {"code": "not-read", "error": "No files were found in C:/x.", "remedy": "thinking"}
    first, second = step("deploy") | {"tries": [empty]}, step("read_project") | {"tries": [empty]}
    again = Rescue(cause="nothing is there", say="I look again.", solvable=True, steps=[NewStep(do="read_project")])
    assert "exactly this error" in " ".join(rescue_problems(again, second, [first, second]))
    other = Rescue(
        cause="nothing is there", say="I get it.", solvable=True,
        steps=[NewStep(do="add_project", words=[Word(name="repository", value="me/shop")])],
    )  # fmt: skip
    assert rescue_problems(other, second, [first, second]) == []


def test_the_engineer_knows_every_page_of_the_website() -> None:
    menu = (ROOT / "frontend/components/layout/nav-routes.ts").read_text(encoding="utf-8")
    known = {page.path.split("?")[0]: page for page in PAGES}
    in_the_menu = dict(re.findall(r'href: "([^"]+)",\s*label: "([^"]+)"', menu))
    assert len(in_the_menu) > 15 and in_the_menu.keys() <= known.keys(), in_the_menu.keys() - known.keys()
    for path, page in known.items():
        if "{" not in path:
            folder = ROOT / "frontend/app/(shell)" / path.strip("/")
            assert (folder / "page.tsx").exists(), f"there is no page {path}"
        assert page.area in {"Dashboard", "Deploy", "Deployments", "Projects", "Approvals", "Settings"}
    page = (ROOT / "frontend/app/(shell)/projects/[projectId]/page.tsx").read_text(encoding="utf-8")
    assert list(PARTS) == re.findall(r'\{ id: "(\w+)", label:', page)
    assert all(f"`{one.word}`" in HOW_IT_WORKS for one in PAGES)


MINE = [
    "me/testing-on-portfolio", "me/Portfolio", "me/Code_review_platform", "me/ForgeOps", "me/diet-diary", "me/chat-server",
    "me/chat-client", "me/Zk-Vault", "me/paisasmart", "me/MERN-Ecommerce", "me/resume-builder-v2",
]  # fmt: skip
CHOOSE = "Get your project from GitHub"


@pytest.mark.parametrize(
    ("said", "first", "where", "repository"),
    [
        ("deploy this to vercel", None, "vercel", None),
        ("deploy the shop to vercel", None, "vercel", None),
        ("deploy diet diary to vercel", "Go to the project 'diet-diary'", "vercel", None),
        # Nobody said GitHub, so nothing is looked for there.
        ("deploy my portfolio on vercel", None, "vercel", None),
        ("deploy the diet diary repo to vercel", "Go to the project 'diet-diary'", "vercel", None),
        ("deploy my repo Portfolio to aws", "Get me/Portfolio from GitHub", "aws", None),
        (r"take zkvault from my github, put it in D:\work and run it in docker",
         r"Get me/Zk-Vault from GitHub into D:\work", "this computer", None),
        ("can u deploy code review platform repo from github to my pc and cloudflare",
         "Get me/Code_review_platform from GitHub", "this computer, cloudflare", None),
        ("github repo paisa smart deploy on vercel and push to new repo paisa-copy",
         "Get me/paisasmart from GitHub", "vercel, github", "paisa-copy"),
        ("deploy https://github.com/me/MERN-Ecommerce to docker", "Get me/MERN-Ecommerce from GitHub", "this computer", None),
        ("deploy https://github.com/facebook/react to docker", "Get facebook/react from GitHub", "this computer", None),
        ("deploy the ecommerce one from github, dont put it on vercel, only docker", CHOOSE, "this computer", None),
        ("i want my chat app from github on my laptop", CHOOSE, "this computer", None),
        ("push this project to github as public repo named my cool app", None, "github", "my-cool-app"),
        ("create a github repo called demo and push the project there", None, "github", "demo"),
        (r"deploy resume builder from github into C:\Users\me\My Projects\resume then to vercel",
         r"Get me/resume-builder-v2 from GitHub into C:\Users\me\My Projects\resume", "vercel", None),
        ("portfolio github se deploy karo vercel pe", "Get me/Portfolio from GitHub", "vercel", None),
        ("Deploy forgeops from github repo to vercel and my pc, name the new repo forgeops-live",
         "Get me/ForgeOps from GitHub", "this computer, vercel, github", "forgeops-live"),
        ("deploy portfolio (github) to docker + vercel", "Get me/Portfolio from GitHub", "this computer, vercel", None),
        ("fetch the repo named testing on portfolio from github and deploy it to vercel",
         "Get me/testing-on-portfolio from GitHub", "vercel", None),
    ],
)  # fmt: skip
def test_what_people_say_becomes_what_they_mean(
    said: str, first: str | None, where: str, repository: str | None
) -> None:
    steps = [step("deploy")]
    projects = ["Shop", "e2e-fixture", "Test project 1", "diet-diary"]
    _ = taken_from_github(said, steps, MINE, projects=projects) or meant_by_name(said, steps, projects, "Shop", MINE)
    assert held_against(said, steps) == []
    assert [one["label"] for one in steps[:-1]] == ([first] if first else [])
    assert (steps[-1]["args"].get("where", ""), steps[-1]["args"].get("repository")) == (where, repository)


def test_what_was_said_last_puts_right_what_was_said_before() -> None:
    deploy = [step("deploy")]
    held_against(f"{WANTED}\nno not aws, and do it step by step", deploy)
    assert deploy[0]["args"]["where"] == "this computer, vercel, cloudflare, github"
    assert deploy[0]["args"]["mode"] == "step by step" and deploy[0]["args"]["repository"] == "testing-on-portfolio"
    held_against(f"{WANTED}\nstep by step\nno, automatic\nname the new repo folio-live", again := [step("deploy")])
    assert (again[0]["args"]["mode"], again[0]["args"]["repository"]) == ("automatic", "folio-live")
    other = [step("deploy")]
    taken_from_github(f"{WANTED}\nno, I mean the diet diary from github", other, MINE)
    assert other[0]["args"]["repository"] == "me/diet-diary"


def test_a_folder_of_windows_does_not_cost_the_whole_order() -> None:
    """The backslash stands alone as everybody writes it. The order was dropped for it, and the answer still promised it."""
    alone = r"""```do
{"steps": [{"do": "add_project", "with": {"folder": "C:\Users\me\Downloads\New folder", "name": "a \"b\""}}]}
```""".replace("\\\\", "\\")
    wanted = block_of(alone)
    assert wanted is not None
    assert wanted["steps"][0]["with"] == {"folder": "C:\\Users\\me\\Downloads\\New folder", "name": 'a "b"'}
    assert is_unreadable("I am on it.\n```do\nnot json\n```") and not is_unreadable("I only say something.")
    assert not is_unreadable(alone)


def test_only_places_somebody_spoke_of_are_gone_to() -> None:
    def where(sentence: str, wanted: str) -> str:
        steps = draft_of({"steps": [{"do": "deploy", "with": {"where": wanted}}]}).steps
        held_against(sentence, steps)
        return str(steps[0]["args"]["where"])

    assert where("put it on docker and vercel", "this computer, vercel, kubernetes, aws") == "this computer, vercel"
    assert "cloudflare" in where("put it on vercel and cloudfare", "vercel, cloudflare"), "misspelled, and still meant"
    assert "this computer" in where("run it on my machine and on vercel", "this computer, vercel")


def test_a_folder_with_every_backslash_twice_is_the_same_folder() -> None:
    steps = draft_of(
        {"steps": [{"do": "add_project", "with": {"repository": "me/a", "folder": r"C:\Users\me\New folder"}}]}
    ).steps
    assert held_against(r"get it into C:\\Users\\me\\New folder", steps) == []


@pytest.mark.parametrize(
    ("said", "github"),
    [
        ("deploy my portfolio to vercel", False),
        ("deploy my portfolio to vercel and push it to github", False),
        ("put it on github as a private repo named shop", False),
        ("push this to a new repo called demo", False),
        ("deploy my portfolio from github", True),
        ("my portfolio is on github, deploy it", True),
        ("deploy my portfolio repo to docker", True),
        ("github se portfolio leke vercel pe daalo", True),
        ("deploy https://github.com/me/shop", True),
    ],
)
def test_github_is_only_looked_at_when_somebody_speaks_of_it(said: str, github: bool) -> None:
    assert speaks_of_github(said) is github


def test_what_a_model_wants_from_github_unasked_stays_a_project_here() -> None:
    def after(projects: list[str], open_one: str, **args: str) -> list[str]:
        steps = [step("add_project", args), step("deploy", {"where": "vercel"})]
        stays_with_their_projects(steps, projects, open_one)
        return [f"{one['do']} {one['args'].get('project', one['args'].get('folder', ''))}".strip() for one in steps]

    assert after(["Portfolio", "Shop"], "Shop", repository="me/portfolio") == ["use_project Portfolio", "deploy"]
    assert after(["Portfolio"], "Portfolio", repository="me/Portfolio") == ["deploy"], "it is open already"
    assert after(["Shop"], "", repository="me/Portfolio") == ["use_project Portfolio", "deploy"], "and that step asks"
    assert after(["Shop"], "", name="portfolio") == ["use_project portfolio", "deploy"], (
        "no empty project is made of a word"
    )
    folder = after([], "", repository="me/Portfolio", folder="C:/work/folio")
    assert folder == ["add_project C:/work/folio", "deploy"], "the folder is on this computer"


def test_a_project_nobody_spoke_of_is_asked_for() -> None:
    def label(said: str) -> str:
        steps = [step("use_project", {"project": "Shop"}), step("deploy")]
        asks_instead_of_guessing(steps, said)
        return str(steps[0]["label"])

    assert label("deploy it to vercel") == "Choose the project"
    assert label("deploy the shop to vercel") == "Go to the project 'Shop'"


def test_my_repo_is_on_github_also_without_the_word() -> None:
    steps = [step("add_project", {"name": "zk-vault"}), step("deploy")]
    assert taken_from_github("deploy my repo Zk Vault to docker", steps, MINE)
    assert steps[0]["args"]["repository"] == "me/Zk-Vault"
    alone = [step("deploy")]
    assert not taken_from_github("deploy the repo to vercel", alone, MINE), "the project that is open has one as well"


def test_one_of_two_that_fit_is_not_taken_by_a_guess() -> None:
    steps = [step("add_project", {"repository": "me/chat-server"}), step("deploy")]
    assert taken_from_github("deploy my chat project from github to vercel", steps, MINE)
    assert steps[0]["label"] == CHOOSE and steps[0]["kept"]["repositories"] == ["me/chat-server", "me/chat-client"]
    said = [step("add_project", {"repository": "me/chat-server"}), step("deploy")]
    assert not taken_from_github("deploy chat server from github", said, MINE)
    assert said[0]["args"]["repository"] == "me/chat-server"


def test_a_folder_nobody_named_is_left_out() -> None:
    def folder(made: str, said: str, known: tuple[str, ...] = ()) -> str:
        steps = [step("add_project", {"repository": "me/chat", "folder": made})]
        without_made_up_folders(steps, said, known)
        return str(steps[0]["args"].get("folder", ""))

    assert folder("C:/work/chat", "deploy chat from github") == ""
    assert folder(r"D:\work", r"get chat from github into D:\work") == r"D:\work"
    assert folder(r"D:\work\chat", r"get chat from github into D:\work") == r"D:\work\chat"
    assert folder("C:/empty", "deploy chat from github", ("C:/empty",)) == "C:/empty"


def test_from_github_is_not_the_project_whose_folder_was_named() -> None:
    steps = [step("use_project", {"project": "projject"}), step("deploy")]
    said = r"in my pc in this folder C:\work\x deploy my project from github"
    assert taken_from_github(said, steps, MINE, projects=["projject"])
    assert [one["do"] for one in steps] == ["add_project", "deploy"] and steps[0]["label"] == CHOOSE
    named = [step("use_project", {"project": "garden"}), step("deploy")]
    assert not taken_from_github("deploy garden, it is from github", named, MINE, projects=["garden"])


def test_nobody_said_where_so_nothing_is_taken_for_it() -> None:
    def where(said: str, before: str = "") -> str:
        steps = [step("deploy", {"where": "this computer"})]
        held_against(said, steps, before=before)
        return str(steps[0]["args"].get("where", ""))

    assert where(r"in my pc in this folder C:\work\x deploy my project") == ""
    assert where("ok do it", "put it on docker") == "this computer"
    assert where("deploy it on my pc") == "this computer"
    steps = [step("deploy", {"where": "github"})]
    held_against("deploy my project from github", steps)
    assert "where" not in steps[0]["args"], "it comes from there and is not sent there"
