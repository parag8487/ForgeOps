# SPDX-License-Identifier: Apache-2.0
"""An image tag or an action version a model names is looked up, because a plausible one that does not exist fails the build."""

from __future__ import annotations

import httpx
import pytest
from src.generation.references import ReferenceChecker

SHA, OTHER = "1" * 40, "2" * 40


def _pkt(line: str) -> str:
    return f"{len(line) + 5:04x}{line}\n"


def _internet(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url.startswith("https://auth.test/"):
        return httpx.Response(200, json={"token": "t"})
    if request.url.host == "registry-1.docker.io":
        if "authorization" not in request.headers:
            return httpx.Response(
                401, headers={"www-authenticate": "Bear" + 'er realm="https://auth.test/token",service="s"'}
            )
        if "/v2/library/node/manifests/22-alpine" in url:
            return httpx.Response(200)
        if "/v2/library/node/" in url:
            return httpx.Response(404)
        return httpx.Response(401)
    if request.url.host == "public.test":
        if "/v2/tools/adapter/tags/list" in url:
            return httpx.Response(200, json={"tags": ["0.9.1", "1.0.0", "1.0.0-arm64", "sha256-abc.sig"]})
        if "/v2/tools/many/tags/list" in url:
            return httpx.Response(200, json={"tags": ["0.1.0"]}, headers={"link": '</v2/tools/many>; rel="next"'})
        return httpx.Response(200 if url.endswith("/tools/adapter/manifests/1.0.0") else 404)
    if request.url.host == "hub.docker.com":
        return httpx.Response(200, json={"results": [{"name": "22-alpine"}, {"name": "22.12-alpine"}]})
    if "github.com/actions/checkout/info/refs" in url:
        body = _pkt("# service=git-upload-pack") + "0000"
        body += (
            _pkt(f"{OTHER} HEAD\0caps") + _pkt(f"{OTHER} refs/heads/main") + _pkt(f"{SHA} refs/tags/v4.2.2") + "0000"
        )
        return httpx.Response(200, text=body)
    if request.url.host == "github.com":
        return httpx.Response(404)
    raise httpx.ConnectError("offline")


@pytest.fixture
def checker() -> ReferenceChecker:
    return ReferenceChecker(httpx.AsyncClient(transport=httpx.MockTransport(_internet)))


async def _found(checker: ReferenceChecker, **files: str) -> list[str]:
    return [
        f"{f.path}: {f.message}" for f in await checker.check({k.replace("_", "/", 1): v for k, v in files.items()})
    ]


async def test_an_image_that_exists_passes_and_one_that_does_not_is_named_with_real_ones(
    checker: ReferenceChecker,
) -> None:
    assert await _found(checker, Dockerfile="FROM node:22-alpine AS build\nFROM build\nFROM scratch\n") == []
    found = await _found(checker, Dockerfile="ARG V=22.99\nFROM node:${V}-alpine\n")
    assert len(found) == 1 and "node:22.99-alpine" in found[0] and "22.12-alpine" in found[0]


async def test_an_image_that_only_gives_a_file_is_looked_up_too(checker: ReferenceChecker) -> None:
    copied = "FROM node:22-alpine AS build\nCOPY --chown=1:1 --from={} /adapter /opt/\nCOPY --from=build /a /b\nCOPY --from=0 /c /d\n"
    assert await _found(checker, Dockerfile=copied.format("public.test/tools/adapter:1.0.0")) == []
    [found] = await _found(checker, Dockerfile=copied.format("public.test/tools/adapter:latest-x86"))
    assert "public.test/tools/adapter:latest-x86" in found and "0.9.1, 1.0.0" in found and "sig" not in found
    mounted = "FROM node:22-alpine\nRUN --mount=type=bind,from=public.test/tools/nothing:2,target=/x cp /x/a /a\n"
    [found] = await _found(checker, Dockerfile=mounted)
    assert "public.test/tools/nothing:2" in found and "no image of that name at all, in any version" in found


async def test_old_versions_from_half_a_list_are_not_suggested(checker: ReferenceChecker) -> None:
    [found] = await _found(checker, Dockerfile="FROM public.test/tools/many:9.9.9\n")
    assert found.endswith("does not exist in its registry.")


async def test_images_in_compose_and_kubernetes_files_are_looked_up_too(checker: ReferenceChecker) -> None:
    compose = "services:\n  a:\n    image: node:0.0.1\n  b:\n    build: .\n    image: node:mine\n"
    manifest = (
        "apiVersion: v1\nkind: Pod\nmetadata: {name: x}\nspec:\n  containers:\n  - {name: x, image: 'node:0.0.2'}\n"
    )
    checked = await checker.check({"stack.yaml": compose, "pod.yaml": manifest})
    assert [("0.0.1" in f.message, "0.0.2" in f.message) for f in checked] == [(True, False), (False, True)]


async def test_the_projects_own_image_and_a_private_one_are_not_called_missing(checker: ReferenceChecker) -> None:
    assert await _found(checker, Dockerfile="FROM corner-shop:1.0\nFROM registry.internal/x:1\n") == []


@pytest.mark.parametrize(
    ("ref", "problem"),
    [
        ("v4.2.2", None),
        (f"{SHA} # v4.2.2", None),
        ("v99", "v99"),
        (f"{'3' * 40} # v4.2.2", SHA),
        (f"{OTHER} # v4.2.2", SHA),
    ],
)
async def test_an_action_version_has_to_exist_and_match_what_its_comment_says(
    checker: ReferenceChecker, ref: str, problem: str | None
) -> None:
    workflow = f"on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n    - uses: actions/checkout@{ref}\n    - uses: ./local\n"
    found = await checker.check({".github/workflows/ci.yml": workflow})
    assert (found == []) if problem is None else (len(found) == 1 and problem in found[0].message)


async def test_an_action_that_does_not_exist_is_caught(checker: ReferenceChecker) -> None:
    workflow = "on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n    - uses: nobody/nothing@v1\n"
    assert "nobody/nothing" in (await checker.check({".github/workflows/ci.yml": workflow}))[0].message


async def test_being_offline_is_not_a_finding() -> None:
    def offline(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    checker = ReferenceChecker(httpx.AsyncClient(transport=httpx.MockTransport(offline)))
    assert await checker.check({"Dockerfile": "FROM node:0.0.1\n"}) == []


async def test_a_version_that_does_not_exist_is_put_right_without_asking_again(checker: ReferenceChecker) -> None:
    """Seen live: three attempts at one action's version, and all the other files waited for it."""

    def workflow(*uses: str) -> str:
        steps = "\n".join(f"    - uses: {one}" for one in uses)
        return f"on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n{steps}\n"

    path, right = ".github/workflows/ci.yml", f"actions/checkout@{SHA} # v4.2.2"
    wrong = workflow("actions/checkout@v99", f"actions/checkout@{'3' * 40} # v4.2.2", f"actions/checkout@{'3' * 40}")
    assert await checker.corrected({path: wrong, "a.txt": wrong}) == {
        path: workflow(right, right, right),
        "a.txt": wrong,
    }
    said = workflow("actions/checkout@v99 # pinned on purpose", '"actions/checkout@v99"')
    assert await checker.corrected({path: said}) == {path: workflow(f"{right} # pinned on purpose", right)}
    good = workflow("actions/checkout@v4.2.2", "actions/checkout@main", "./local", "nobody/nothing@v1")
    assert await checker.corrected({path: good}) == {path: good}, "what exists stays, and so does what nobody knows"
