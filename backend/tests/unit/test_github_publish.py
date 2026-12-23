# SPDX-License-Identifier: Apache-2.0
"""What reaches a repository is the project's own files, and nothing in the repository is lost."""

from __future__ import annotations

import httpx
import pytest
from src.deployments.github_publish import Destination, GitHubRepository, PublishError

from tests.support.fake_github import FakeGitHub

PNG = b"\x89PNG\r\n\x1a\n\x00\x00"
PROJECT = {"server.js": b"listen()\n", "Dockerfile": b"FROM node:22-slim\n", "logo.png": PNG}


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub()


def _open(github: FakeGitHub, name: str = "me/shop", token: str = "good") -> GitHubRepository:
    client = httpx.AsyncClient(transport=httpx.MockTransport(github))
    return GitHubRepository(client, repository=name, token=token)


async def test_a_new_repository_holds_exactly_the_projects_files(github: FakeGitHub) -> None:
    created: list[str] = []

    async def note() -> None:
        created.append("yes")

    done = await _open(github).publish(PROJECT, Destination(create=True, private=True), name="run-1", on_created=note)
    assert github.files("me/shop") == PROJECT, "no README, no marker and no other file of ours"
    assert github.repositories["me/shop"]["private"] is True and created == ["yes"]
    assert done.branch == "main" and done.commit_sha == github.repositories["me/shop"]["refs"]["main"]
    assert sorted(done.changed) == sorted(PROJECT)


async def test_an_organisations_repository_is_created_in_the_organisation(github: FakeGitHub) -> None:
    await _open(github, "acme/shop").publish(PROJECT, Destination(create=True), name="run-1")
    assert github.files("acme/shop") == PROJECT and list(github.repositories) == ["acme/shop"]


async def test_a_run_that_stopped_after_creating_the_repository_goes_on(github: FakeGitHub) -> None:
    github.repository("me/shop")
    with pytest.raises(PublishError, match="already exists") as refused:
        await _open(github).publish(PROJECT, Destination(create=True), name="run-1")
    assert refused.value.user_must
    await _open(github).publish(PROJECT, Destination(create=True, created=True), name="run-1")
    assert github.files("me/shop") == PROJECT


async def test_what_the_project_does_not_have_stays_in_the_repository(github: FakeGitHub) -> None:
    github.repository("me/shop", {"server.js": b"old()\n", "docs/photo.jpg": PNG, "logo.png": PNG})
    done = await _open(github).publish(PROJECT, Destination(), name="run-1")
    assert github.files("me/shop") == {**PROJECT, "docs/photo.jpg": PNG}
    assert sorted(done.changed) == ["Dockerfile", "server.js"], "the logo was there already"


async def test_publishing_the_same_again_makes_no_commit(github: FakeGitHub) -> None:
    github.repository("me/shop", {})
    first = await _open(github).publish(PROJECT, Destination(), name="run-1")
    commits = len(github.commits)
    again = await _open(github).publish(PROJECT, Destination(), name="run-1")
    assert again.commit_sha == first.commit_sha and again.changed == [] and len(github.commits) == commits


async def test_windows_line_endings_are_not_a_change_and_are_not_committed(github: FakeGitHub) -> None:
    github.repository("me/shop", {"server.js": b"a()\nb()\n", "run.bat": b"@echo\r\n"})
    files = {"server.js": b"a()\r\nb()\r\n", "run.bat": b"@echo\r\n", "new.js": b"c()\r\n", "logo.png": PNG}
    done = await _open(github).publish(files, Destination(), name="run-1")
    assert sorted(done.changed) == ["logo.png", "new.js"]
    assert github.files("me/shop")["new.js"] == b"c()\n" and github.files("me/shop")["logo.png"] == PNG


async def test_a_script_can_be_run_and_stays_runnable(github: FakeGitHub) -> None:
    repo = github.repository("me/shop", {})
    repo["refs"]["main"] = github.commit({"gradlew": ("100755", github.blob(b"old"))}, "start", [])
    await _open(github).publish({"gradlew": b"new", "start.sh": b"#!/bin/sh\n", "a.txt": b"x"}, Destination(), name="r")
    assert github.modes("me/shop") == {"gradlew": "100755", "start.sh": "100755", "a.txt": "100644"}


async def test_a_commit_made_in_between_is_kept(github: FakeGitHub) -> None:
    github.repository("me/shop", {"server.js": b"old()\n"})
    github.on["PATCH", "git/refs/heads/main"] = lambda: github.push("me/shop", "theirs.txt", b"work")
    await _open(github).publish(PROJECT, Destination(), name="run-1")
    assert github.files("me/shop") == {**PROJECT, "theirs.txt": b"work"}


async def test_a_branch_is_created_only_when_that_was_asked_for(github: FakeGitHub) -> None:
    github.repository("me/shop", {"server.js": b"old()\n"})
    with pytest.raises(PublishError, match="no branch 'staging'"):
        await _open(github).publish(PROJECT, Destination(branch="staging"), name="run-1")
    await _open(github).publish(PROJECT, Destination(branch="staging", new_branch=True), name="run-1")
    assert github.files("me/shop", "staging") == PROJECT
    assert github.files("me/shop") == {"server.js": b"old()\n"}


async def test_a_pull_request_leaves_the_branch_alone_and_is_opened_once(github: FakeGitHub) -> None:
    github.repository("me/shop", {"server.js": b"old()\n"})
    where = Destination(pull_request=True, title="Deploy the shop", body="Two files.")
    done = await _open(github).publish(PROJECT, where, name="run-1")
    assert github.files("me/shop") == {"server.js": b"old()\n"}
    assert github.files("me/shop", done.source_branch or "") == PROJECT
    assert (done.pr_number, done.pr_state) == (1, "open") and "run-1" in (done.source_branch or "")
    pull = github.repositories["me/shop"]["pulls"][0]
    assert (pull["title"], pull["body"]) == ("Deploy the shop", "Two files.")

    changed = {**PROJECT, "Dockerfile": b"FROM node:22\n"}
    again = await _open(github).publish(changed, where, name="run-1")
    assert again.pr_number == 1 and len(github.repositories["me/shop"]["pulls"]) == 1
    assert github.files("me/shop", again.source_branch or "") == changed


async def test_nothing_to_propose_opens_no_pull_request(github: FakeGitHub) -> None:
    github.repository("me/shop", PROJECT)
    done = await _open(github).publish(PROJECT, Destination(pull_request=True), name="run-1")
    assert done.pr_number is None and github.repositories["me/shop"]["pulls"] == [] and done.changed == []


async def test_a_pull_request_somebody_closed_is_not_opened_behind_their_back(github: FakeGitHub) -> None:
    github.repository("me/shop", {"server.js": b"old()\n"})
    await _open(github).publish(PROJECT, Destination(pull_request=True), name="run-1")
    github.repositories["me/shop"]["pulls"][0]["state"] = "closed"
    with pytest.raises(PublishError, match="closed without being merged") as refused:
        await _open(github).publish(PROJECT, Destination(pull_request=True), name="run-1")
    assert refused.value.user_must


@pytest.mark.parametrize(
    ("name", "token", "push", "said"),
    [
        ("me/shop", "expired", True, "Connect GitHub again"),
        ("me/nothing", "good", True, "cannot see"),
        ("me/shop", "good", False, "may not write"),
    ],
)
async def test_a_refusal_says_what_to_do(github: FakeGitHub, name: str, token: str, push: bool, said: str) -> None:
    github.repository("me/shop", {"a": b"b"}, push=push)
    with pytest.raises(PublishError, match=said) as refused:
        await _open(github, name, token).publish(PROJECT, Destination(), name="run-1")
    assert refused.value.user_must


async def test_only_what_github_shows_counts_as_published(github: FakeGitHub) -> None:
    github.repository("me/shop", {"server.js": b"old()\n"})
    repo = _open(github)
    done = (await repo.publish(PROJECT, Destination(), name="run-1")).as_details()
    assert await repo.missing(done) is None
    github.push("me/shop", "later.txt", b"x")
    assert await repo.missing(done) is None, "a newer commit on top is fine"
    github.repositories["me/shop"]["refs"]["main"] = github.commit({}, "rewritten", [])
    assert "is not on 'main'" in (await repo.missing(done) or "")

    github.repository("me/other", {"server.js": b"old()\n"})
    repo = _open(github, "me/other")
    asked = (await repo.publish(PROJECT, Destination(pull_request=True), name="run-1")).as_details()
    assert await repo.missing(asked) is None
    pull = github.repositories["me/other"]["pulls"][0]
    pull["state"] = "closed"
    assert "closed without being merged" in (await repo.missing(asked) or "")
    pull["merged"] = True
    assert await repo.missing(asked) is None


async def test_a_failing_github_is_asked_again_and_then_reported(github: FakeGitHub) -> None:
    github.repository("me/shop", {"a": b"b"})
    github.on["GET", "git/ref/heads/main"] = lambda: httpx.Response(502, text="bad gateway")
    await _open(github).publish(PROJECT, Destination(), name="run-1")

    always = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503, text="down")))
    with pytest.raises(PublishError, match="503") as refused:
        await GitHubRepository(always, repository="me/shop", token="good", pause=0).publish(
            PROJECT, Destination(), name="r"
        )
    assert not refused.value.user_must


async def test_a_protected_branch_is_not_mistaken_for_a_busy_one(github: FakeGitHub) -> None:
    github.repository("me/shop", {"a": b"b"})
    refusal = httpx.Response(422, json={"message": "Protected branch update failed for refs/heads/main."})
    github.on["PATCH", "git/refs/heads/main"] = lambda: refusal
    with pytest.raises(PublishError, match="Publish with a pull request instead") as refused:
        await _open(github).publish(PROJECT, Destination(), name="run-1")
    assert refused.value.user_must
