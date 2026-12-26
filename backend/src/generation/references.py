# SPDX-License-Identifier: Apache-2.0
"""Looks up the image tags and action versions a generated file names.

A model writes a version that looks right far more often than one it has checked, and `node:22.99-alpine` fails only when
somebody builds it. Registries and GitHub answer this without credentials. Only a definite "that does not exist" is
reported: a private registry, a rate limit or no network means unknown, and unknown is never a problem.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

import httpx
import yaml

from .artifact_checks import artifact_kind, logical_dockerfile
from .gate import Finding

_ACCEPT: Final = ", ".join(
    f"application/vnd.{kind}+json"
    for kind in (
        "oci.image.index.v1",
        "docker.distribution.manifest.list.v2",
        "oci.image.manifest.v1",
        "docker.distribution.manifest.v2",
    )
)
_USES: Final = re.compile(
    r"^\s*(?:-\s*)?uses:\s*[\"']?(?P<repo>[\w.-]+/[\w.-]+)(?:/[^@\s\"']+)?@(?P<ref>[^\s\"'#]+)[\"']?(?:\s*#\s*(?P<said>v?\d[\w.]*))?",
    re.M,
)
_TIMEOUT: Final = 8.0
_KEEP_SECONDS: Final = 3600.0


class ReferenceChecker:
    """Answers are kept for an hour, because a retry asks about the same versions again."""

    def __init__(self, http: httpx.AsyncClient | None = None) -> None:
        self._http = http or httpx.AsyncClient(follow_redirects=True, headers={"User-Agent": "forgeops"})
        self._known: dict[str, tuple[float, Any]] = {}

    async def check(self, files: Mapping[str, str]) -> list[Finding]:
        questions: list[Awaitable[Finding | None]] = []
        for path, content in files.items():
            kind = artifact_kind(path, content)
            if kind == "workflow":
                questions += [self._action(path, **m.groupdict()) for m in _USES.finditer(content)]
            questions += [self._image(path, image) for image in sorted(_images(kind, content))]
        answers = await asyncio.gather(*questions, return_exceptions=True)
        return [a for a in answers if isinstance(a, Finding)]

    async def corrected(self, files: Mapping[str, str]) -> dict[str, str]:
        """The same files, with every action at a version that exists where the one written does not.

        Only the newest release of the same action is put there, by its commit. Which image or which other action would do is
        for the writer to say.
        """
        right = dict(files)
        for path, content in files.items():
            if artifact_kind(path, content) != "workflow":
                continue
            for found in reversed(
                list(_USES.finditer(content))
            ):  # from the end, so that what comes before stays in place
                repo, ref, said = found["repo"], found["ref"], found["said"]
                refs = await self._remember(f"refs {repo}", lambda repo=repo: self._refs(repo))
                if not refs or await self._action(path, repo, ref, said) is None:
                    continue
                known = next((t for t in (said, f"v{said}") if said and f"tags/{t}" in refs), None)
                newest = (known, refs[f"tags/{known}"]) if known else _newest(refs)
                if newest is not None:
                    fixed = re.sub("[\"']", "", found.group().split("@", 1)[0]) + f"@{newest[1]} # {newest[0]}"
                    right[path] = right[path][: found.start()] + fixed + right[path][found.end() :]
        return right

    async def _remember(self, key: str, ask: Callable[[], Awaitable[Any]]) -> Any:
        """The answer, or None when there is none to be had. A failure to ask is not remembered."""
        kept = self._known.get(key)
        if kept is not None and time.monotonic() - kept[0] < _KEEP_SECONDS:
            return kept[1]
        try:
            answer = await asyncio.wait_for(ask(), timeout=_TIMEOUT * 2)
        except (httpx.HTTPError, TimeoutError, ValueError):
            return None
        if answer is not None:
            self._known[key] = (time.monotonic(), answer)
        return answer

    # ── images ────────────────────────────────────────────────────────────────

    async def _image(self, path: str, image: str) -> Finding | None:
        registry, repository, reference = _parse(image)
        exists = await self._remember(f"image {image}", lambda: self._manifest_exists(registry, repository, reference))
        if exists is not False:
            return None
        real = await self._remember(f"tags {image}", lambda: self._similar_tags(registry, repository, reference)) or []
        hint = f" Tags that do exist: {', '.join(real)}." if real else ""
        if registry != "registry-1.docker.io" and not real:
            named = await self._remember(f"repository {image}", lambda: self._has_repository(registry, repository))
            hint = " There is no image of that name at all, in any version." if named is False else ""
        return Finding(path, f"the image '{image}' does not exist in its registry.{hint}")

    async def _manifest_exists(self, registry: str, repository: str, reference: str) -> bool | None:
        response = await self._asked("HEAD", registry, repository, f"manifests/{reference}")
        return {200: True, 404: False}.get(response.status_code) if response is not None else None

    async def _has_repository(self, registry: str, repository: str) -> bool | None:
        answer = await self._asked("GET", registry, repository, "tags/list")
        return {200: True, 404: False}.get(answer.status_code) if answer is not None else None

    async def _asked(self, method: str, registry: str, repository: str, what: str) -> httpx.Response | None:
        """A registry's answer. Most want a token first, which they give to anybody."""
        url = f"https://{registry}/v2/{repository}/{what}"
        headers = {"Accept": _ACCEPT if method == "HEAD" else "application/json"}
        response = await self._http.request(method, url, headers=headers, timeout=_TIMEOUT)
        challenge = response.headers.get("www-authenticate", "")
        if response.status_code == 401 and challenge.lower().startswith("bearer "):
            fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
            realm = fields.pop("realm", "")
            if not realm.startswith("https://"):
                return None
            fields["scope"] = f"repository:{repository}:pull"
            token = (await self._http.get(realm, params=fields, timeout=_TIMEOUT)).json()
            headers["Authorization"] = "Bear" + f"er {token.get('token') or token.get('access_token')}"
            response = await self._http.request(method, url, headers=headers, timeout=_TIMEOUT)
        return response

    async def _similar_tags(self, registry: str, repository: str, reference: str) -> list[str]:
        number = re.match(r"v?(\d+)", reference)
        if registry != "registry-1.docker.io":
            answer = await self._asked("GET", registry, repository, "tags/list?n=1000")
            if answer is None or answer.status_code != 200 or "link" in answer.headers:
                return []  # the first page of several has the oldest ones
            versions = [t for t in answer.json().get("tags") or [] if re.fullmatch(r"v?\d+(?:\.\d+)*", str(t))]
            return sorted(versions, key=lambda t: [int(n) for n in re.findall(r"\d+", t)])[-6:]
        suffix = reference.rpartition("-")[2] if "-" in reference else ""
        response = await self._http.get(
            f"https://hub.docker.com/v2/repositories/{repository}/tags",
            params={"page_size": 100, "name": number.group(1) if number else reference[:12]},
            timeout=_TIMEOUT,
        )
        names = [str(r.get("name")) for r in response.json().get("results") or []]
        fitting = [
            n
            for n in names
            if (not suffix or n.endswith(suffix)) and (not number or n.lstrip("v").startswith(number.group(1)))
        ]
        return sorted(fitting, key=lambda n: (len(n), n))[:6]

    # ── actions ───────────────────────────────────────────────────────────────

    async def _action(self, path: str, repo: str, ref: str, said: str | None) -> Finding | None:
        refs = await self._remember(f"refs {repo}", lambda: self._refs(repo))
        if refs is None:
            return None
        if not refs:
            return Finding(path, f"the action '{repo}' does not exist on GitHub")
        if re.fullmatch(r"[0-9a-f]{40}", ref):
            expected = refs.get(f"tags/{said}") or refs.get(f"tags/v{said}") if said else None
            if expected and expected != ref:
                return Finding(path, f"'{repo}@{ref}' is not {said}; the commit of {said} is {expected}")
            if expected or ref in refs.values():
                return None
            newest = _newest(refs)
            return Finding(
                path,
                f"'{repo}@{ref}' is not the commit of any release{f'; {newest[0]} is {newest[1]}' if newest else ''}",
            )
        if f"tags/{ref}" in refs or f"heads/{ref}" in refs:
            return None
        newest = _newest(refs)
        return Finding(
            path, f"'{repo}' has no version '{ref}'{f'; its newest release is {newest[0]}' if newest else ''}"
        )

    async def _refs(self, repo: str) -> dict[str, str] | None:
        """Every branch and tag with its commit. Empty when the repository does not exist."""
        response = await self._http.get(
            f"https://github.com/{repo}/info/refs",
            params={"service": "git-upload-pack"},
            headers={"User-Agent": "git/2.47.0"},
            timeout=_TIMEOUT,
        )
        if response.status_code in (401, 404):
            return {}
        if response.status_code != 200:
            return None
        found: dict[str, str] = {}
        for sha, name in re.findall(r"([0-9a-f]{40}) refs/((?:heads|tags)/[^\s\0]+)", response.text):
            # `^{}` is the commit an annotated tag points at, which is what a workflow is pinned to.
            found[name.removesuffix("^{}")] = sha
        return found or None


def _newest(refs: Mapping[str, str]) -> tuple[str, str] | None:
    versions = []
    for name, sha in refs.items():
        if match := re.fullmatch(r"tags/(v?(\d+)\.(\d+)\.(\d+))", name):
            versions.append((tuple(int(match.group(i)) for i in (2, 3, 4)), match.group(1), sha))
    return max(versions)[1:] if versions else None


def _parse(image: str) -> tuple[str, str, str]:
    name, _, digest = image.partition("@")
    first, slash, rest = name.partition("/")
    remote = bool(slash) and ("." in first or ":" in first or first == "localhost")
    registry, repository = (first, rest) if remote else ("registry-1.docker.io", name)
    repository, _, tag = repository.partition(":")
    if registry in ("docker.io", "index.docker.io"):
        registry = "registry-1.docker.io"
    if registry == "registry-1.docker.io" and "/" not in repository:
        repository = f"library/{repository}"
    return registry, repository, digest or tag or "latest"


def _images(kind: str | None, content: str) -> set[str]:
    if kind == "dockerfile":
        return _base_images(logical_dockerfile(content))
    if kind not in {"compose", "kubernetes"}:
        return set()
    try:
        documents = [d for d in yaml.safe_load_all(content) if isinstance(d, Mapping)]
    except yaml.YAMLError:
        return set()
    found: set[str] = set()
    if kind == "compose":
        for document in documents:
            services = document.get("services")
            for service in services.values() if isinstance(services, Mapping) else ():
                # With `build`, `image` is the name the result is given and not something to pull.
                if isinstance(service, Mapping) and service.get("image") and not service.get("build"):
                    found.add(str(service["image"]))
    else:
        found = {str(v) for v in _walk(documents, "image") if isinstance(v, str)}
    return {i for i in found if "$" not in i and "{" not in i and i.strip()}


def _walk(node: Any, key: str) -> list[Any]:
    if isinstance(node, Mapping):
        return [v for k, v in node.items() if k == key] + [x for v in node.values() for x in _walk(v, key)]
    if isinstance(node, list):
        return [x for item in node for x in _walk(item, key)]
    return []


def _base_images(body: str) -> set[str]:
    arguments: dict[str, str] = {}
    stages: set[str] = set()
    images: set[str] = set()
    for line in body.splitlines():
        if (arg := re.match(r"(?i)^\s*ARG\s+(\w+)=[\"']?([^\"'\s]*)", line)) and not images and not stages:
            arguments[arg.group(1)] = arg.group(2)
        start = re.match(r"(?i)^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", line)
        if not start:
            continue
        image = re.sub(r"\$\{?(\w+)(?::-[^}]*)?\}?", lambda m: arguments.get(m.group(1), "$"), start.group(1))
        if image.lower() not in stages and image != "scratch" and "$" not in image:
            images.add(image)
        if start.group(2):
            stages.add(start.group(2).lower())
    # A stage can also take a file out of an image that nothing is built on.
    for image in re.findall(r"(?im)^\s*(?:COPY|ADD|RUN)\b.*?(?:--from=|,from=)([^\s,]+)", body):
        if image.lower() not in stages and not image.isdigit() and "$" not in image:
            images.add(image)
    return images
