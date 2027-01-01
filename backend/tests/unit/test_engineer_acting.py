# SPDX-License-Identifier: Apache-2.0
"""What the engineer can do, how its words become steps, and what is done about an error that is known."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest
from src.engineer.acting import AsItIsWritten, block_of, placeholder, visible_part
from src.engineer.catalogue import (
    CATALOGUE,
    NOT_DONE,
    draft_of,
    goes_further,
    held_against,
    how_to_act,
    step,
    with_what_it_needs,
)
from src.engineer.solving import NewStep, Rescue, Word, known_remedy, rescue_problems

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
