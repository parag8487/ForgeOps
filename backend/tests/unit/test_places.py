# SPDX-License-Identifier: Apache-2.0
"""Where a project can go, and what somebody means when they say it."""

from __future__ import annotations

import pytest
from src.core.places import delivered_in_order, in_words, missing_places, place_of_option, places_named, places_said

ASKED = r"""get the project code review platform from github and in this dir C:\Users\me\Downloads\New folder\fs as workspace
and deploy it to vercel and docker container on my pc also push to github as a private repo named test-code-review-122
also deploy to cloudflare

add the needed secrets as dummy secretts"""


@pytest.mark.parametrize(
    ("sentence", "places"),
    [
        (ASKED, ["computer", "vercel", "cloudflare", "github"]),
        (
            "i told deploy it to vercel and cloud flare and also on my pc to docker",
            ["computer", "vercel", "cloudflare"],
        ),
        ("clone it from github and deploy it on vercel", ["vercel"]),
        ("get shop from GitHub and run it here with docker", ["computer"]),
        ("deploy it, but not to Vercel, to Cloudflare", ["cloudflare"]),
        ("use cloudflare instead of vercel", ["cloudflare"]),
        ("don't deploy to aws, run it on this computer", ["computer"]),
        ("put a docker image on AWS", ["aws"]),
        ("run it on my pc in docker and on aws too", ["computer", "aws"]),
        ("push it to my github", ["github"]),
        ("is it running?", []),
        ("deploy it", []),
    ],
)
def test_the_places_somebody_names_are_the_ones_it_goes_to(sentence: str, places: list[str]) -> None:
    assert places_said(sentence) == places


def test_a_list_of_places_in_other_words() -> None:
    assert places_named("Vercel, my pc and cloudflare pages") == (["computer", "vercel", "cloudflare"], [])
    assert places_named("vercel, netlify") == (["vercel"], ["netlify"])
    assert places_named("") == ([], [])
    assert in_words(["github", "computer", "vercel"]) == "this computer, with Docker, Vercel and GitHub"


def test_an_option_is_one_place_or_none() -> None:
    for label, place in {
        "Your own computer, in Docker": "computer",
        "AWS with ECS Fargate": "aws",
        "Vercel (serverless)": "vercel",
        "GitHub repository": "github",
    }.items():
        found = place_of_option(label)
        assert found is not None and found.id == place, label
    assert place_of_option("Vercel or Cloudflare Pages") is None and place_of_option("A rented server") is None


def test_the_own_computer_is_first_and_the_rest_keeps_its_order() -> None:
    steps = [{"kind": k, "n": n} for n, k in enumerate(("github", "vercel", "compose", "manual", "docker", "opentofu"))]
    assert [s["kind"] for s in delivered_in_order(steps)] == [
        "compose",
        "docker",
        "vercel",
        "github",
        "opentofu",
        "manual",
    ]
    assert [p.id for p in missing_places(["vercel", "cloudflare", "computer"], {"docker", "vercel"})] == ["cloudflare"]
