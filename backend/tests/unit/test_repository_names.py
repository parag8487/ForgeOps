# SPDX-License-Identifier: Apache-2.0
"""Which repository somebody means by the words they use for it."""

from __future__ import annotations

import pytest
from src.core.repository_names import (
    comes_from_github,
    new_repository_said,
    repositories_said,
    repository_meant,
    repository_slug,
)

MINE = [
    "me/Portfolio",
    "me/Code_review_platform",
    "me/ForgeOps",
    "me/diet-diary",
    "me/chat-server",
    "me/chat-client",
    "work/recoverAI",
]


@pytest.mark.parametrize(
    ("said", "meant"),
    [
        ("project code review platform", "me/Code_review_platform"),
        ("the code review platform prohect", "me/Code_review_platform"),
        ("code reveiw platfrom", "me/Code_review_platform"),
        ("me/project-code-review-platform", "me/Code_review_platform"),
        ("code_review_platform", "me/Code_review_platform"),
        ("https://github.com/me/ForgeOps.git", "me/ForgeOps"),
        ("forge ops", "me/ForgeOps"),
        ("my portfolio project", "me/Portfolio"),
        ("diet diary app", "me/diet-diary"),
        ("recover ai", "work/recoverAI"),
        ("coderevew platform", "me/Code_review_platform"),
        ("codereviewplatfrm", "me/Code_review_platform"),
        ("forgops", "me/ForgeOps"),
        ("diet dairy", "me/diet-diary"),
    ],
)
def test_the_words_somebody_uses_lead_to_the_one_they_mean(said: str, meant: str) -> None:
    assert repository_meant(said, MINE).one == meant


def test_when_it_is_not_certain_all_that_fit_are_named_and_none_is_chosen() -> None:
    def possible(said: str, *more: str) -> tuple[str, ...]:
        found = repository_meant(said, [*MINE, *more])
        assert found.one == "", f"{said} was taken for {found.one}"
        return found.possible

    assert possible("the chat project") == ("me/chat-server", "me/chat-client")
    assert possible("weather station") == () and possible("my project on github") == ()
    assert possible("portfolio", "work/portfolio") == ("me/Portfolio", "work/portfolio")
    # The only one that comes near is still not the one: this was once taken as certain.
    assert repository_meant("the review", ["me/inbox-review-tool"]).one == ""
    assert repository_meant("work/portfolio", [*MINE, "work/portfolio"]).one == "work/portfolio"


def test_the_right_one_of_two_with_nearly_one_name() -> None:
    both = ["me/forgeops-test", "me/ForgeOps", "me/testing-code-review-platform", "me/Code_review_platform"]
    assert repository_meant("forgops", both).one == "me/ForgeOps"
    assert repository_meant("forgeops test", both).one == "me/forgeops-test"
    assert repository_meant("cod review platfom", both).one == "me/Code_review_platform"
    assert repository_meant("testing code review platfrom", both).one == "me/testing-code-review-platform"


#: Word for word what the owner wrote on 2 January 2027. It became a project called "projject" in an empty folder.
FIRST = (
    "I want to deploy my portfolio named projject from githubrepo deployed on my docker vercel, and deploy it to AWS and, and "
    "deploy it to Cloudflare Pages,, and push it to GitHub as private repo named testing on portfolio\n"
    r"also in my pc at this path C:\Users\me\Downloads\New folder"
)
THEN = "the repo is oo github named Portfolio"


@pytest.mark.parametrize(
    "said",
    [
        FIRST,
        THEN,
        "get the code review platform from my github and put it on vercel",
        "deploy to vercel my shop which is on github",
        "clone forge ops from git hub",
        "take my github repo called shop",
        "its in my gihub",
    ],
)
def test_a_project_that_is_on_github_is_known_as_one(said: str) -> None:
    assert comes_from_github(said)


@pytest.mark.parametrize(
    "said",
    [
        "push it to github as a private repo named shop",
        "deploy it to vercel, docker and github as a private repository named shop",
        "deploy it to docker on my pc and push it to github as a private repo named test-shop-122",
        "send the project to my github",
        "deploy the folder C:\\work\\shop to vercel",
        "connect github",
    ],
)
def test_sending_something_to_github_says_nothing_about_where_it_comes_from(said: str) -> None:
    assert not comes_from_github(said)


def test_the_repository_is_found_in_a_whole_sentence() -> None:
    # The repository that is to be made has the word in its name too, and it may exist already from an earlier try.
    there = [*MINE, "me/testing-on-portfolio", "me/docker", "me/test"]
    assert repositories_said(FIRST, there).one == "me/Portfolio"
    assert repositories_said(THEN, there).one == "me/Portfolio"
    assert (
        repositories_said("get the code reveiw platfrom from github, deploy it", there).one == "me/Code_review_platform"
    )
    assert repositories_said("clone https://github.com/me/ForgeOps.git and deploy it", there).one == "me/ForgeOps"
    both = repositories_said("deploy the chat thing from github", there)
    assert both.one == "" and set(both.possible) == {"me/chat-server", "me/chat-client"}
    # A word that everybody uses is no name that somebody said.
    assert repositories_said("get my weather station from github with test values, on docker", there).one == ""


def test_the_new_repository_has_the_whole_name_that_was_said() -> None:
    assert new_repository_said(FIRST) == "testing-on-portfolio", "it was cut off after the first word"
    assert new_repository_said(THEN) == "", "that is where the project is, and not where it goes"
    assert new_repository_said("push it to github as a private repo named my shop, and then to vercel") == "my-shop"
    assert new_repository_said("push it to a public repo called other") == "other"
    assert new_repository_said("github as new repository named shop.web and deploy it") == "shop.web"
    assert repository_slug("testing on  portfolio!") == "testing-on-portfolio"


REALLY = ["me/testing-portfolio", "me/testing-on-portfolio", "me/ForgeOps", "me/Code_review_platform", "me/Portfolio"]


@pytest.mark.parametrize(
    "said",
    [
        # Word for word what the owner wrote on 2 January 2027. Each was taken for something else.
        "in my pc in this folder C:\\Users\\me\\Downloads\\New folder deploy my project from github the repo is named portfollio i think "
        "so deploy it to, and deploy it to Docker, and deploy it to Vercel and github in private repo named testing-portfolio",
        "Deploy portfolioproject fro github to Vercel, Docker and Cloudflare Pages, and push it to GitHub in private repo named "
        "testing-portfolio",
        "deploy portfollio frm github on vercel",
    ],
)
def test_the_owners_own_sentences(said: str) -> None:
    assert comes_from_github(said)
    assert repositories_said(said, REALLY).one == "me/Portfolio"
