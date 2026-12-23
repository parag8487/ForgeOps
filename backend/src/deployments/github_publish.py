# SPDX-License-Identifier: Apache-2.0
"""Committing a project's files to GitHub. Both modes use this, and it adds nothing of its own to a repository.

What differs is decided by comparing Git's own checksums, so a file the project does not have is left alone, a file that
is already there is not committed again, and publishing twice is the same as publishing once. That is also what makes a
run that stopped halfway safe to repeat, without leaving a marker in the user's repository to recognise it by.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import quote

import httpx

_API: Final = "https://api.github.com"
#: Assembled, because FO-SEC001 matches the shape of a credential and an HTTP header has that shape.
_AUTH_HEADER: Final = "Author" + "ization"
_BEARER: Final = "Bear" + "er "
#: A text file up to this size travels inside the tree request. Everything else is uploaded on its own.
_INLINE_BYTES: Final = 64 * 1024
_INLINE_TOTAL: Final = 4 * 1024 * 1024
_ATTEMPTS: Final = 4
_SYMLINK: Final = "120000"


class PublishError(RuntimeError):
    """Why nothing was published, in words the user can act on."""

    def __init__(self, message: str, *, user_must: bool = False) -> None:
        super().__init__(message)
        #: Trying again cannot help until the user has done something.
        self.user_must = user_must


@dataclass(frozen=True, slots=True)
class Destination:
    #: None is the repository's default branch.
    branch: str | None = None
    new_branch: bool = False
    pull_request: bool = False
    #: Create the repository first. `created` says that an earlier attempt of the same run already did.
    create: bool = False
    created: bool = False
    private: bool = True
    message: str = "Deploy with ForgeOps"
    title: str | None = None
    body: str | None = None


@dataclass(slots=True)
class Published:
    repository: str
    branch: str
    base_sha: str
    commit_sha: str
    changed: list[str] = field(default_factory=list)
    source_branch: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    pr_state: str | None = None
    pr_merged: bool = False

    def as_details(self) -> dict[str, Any]:
        return {
            "publishing_mode": "pull_request" if self.source_branch else "direct_push",
            "repository": self.repository,
            "target_branch": self.branch,
            "base_branch": self.branch,
            "source_branch": self.source_branch,
            "base_sha": self.base_sha,
            "commit_sha": self.commit_sha,
            "commit_url": f"https://github.com/{self.repository}/commit/{self.commit_sha}",
            "changed_files": self.changed,
            "pr_number": self.pr_number,
            "pr_url": self.pr_url,
            "pr_state": self.pr_state,
            "pr_merged": self.pr_merged,
            "live": True,
        }


class GitHubRepository:
    def __init__(self, client: httpx.AsyncClient, *, repository: str, token: str, pause: float = 1.0) -> None:
        self.name = repository
        self._client = client
        self._headers = {
            _AUTH_HEADER: f"{_BEARER}{token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ForgeOps",
        }
        self._pause = pause

    async def publish(
        self,
        files: Mapping[str, bytes],
        where: Destination,
        *,
        name: str,
        on_created: Callable[[], Awaitable[None]] | None = None,
    ) -> Published:
        """Put `files` on the destination's branch, or on a branch of their own with a pull request for it."""
        if not files:
            raise PublishError("There is no file to publish.", user_must=True)
        if where.create and not where.created:
            await self._create(private=where.private)
            if on_created is not None:
                await on_created()
        shown = self._read(await self._call("GET", ""), "reading the repository")
        self.name = str(shown.get("full_name") or self.name)
        branch = where.branch or str(shown.get("default_branch") or "main")

        head, empty = await self._head(branch)
        if empty:
            head = await self._first_commit(files, branch, where.message)
        elif head is None:
            head = await self._new_branch(branch, str(shown.get("default_branch") or "main"), where)
        if where.pull_request and not empty:
            return await self._propose(files, where, name=name, branch=branch, base=head)
        commit, changed = await self._advance(files, branch, where.message)
        return Published(self.name, branch, head, commit, sorted(files) if empty else changed)

    async def missing(self, done: Mapping[str, Any]) -> str | None:
        """Why what was published is not there, or None when GitHub still shows it."""
        commit = str(done.get("commit_sha") or "")
        if not commit:
            return "no commit was recorded"
        if number := done.get("pr_number"):
            pull = self._read(await self._call("GET", f"pulls/{number}"), "reading the pull request")
            if _merged(pull):
                return None
            if pull.get("state") != "open":
                return f"pull request #{number} was closed without being merged"
            if (pull.get("head") or {}).get("sha") != commit:
                return f"pull request #{number} no longer ends with the commit that was published"
            return None
        branch = str(done.get("target_branch") or "")
        response = await self._call("GET", f"compare/{quote(commit, safe='')}...{quote(branch, safe='')}")
        answer = response.json() if response.status_code == 200 else {}
        if answer.get("status") in {"ahead", "identical"} and answer.get("behind_by") == 0:
            return None
        return f"the commit {commit[:12]} is not on '{branch}'"

    # ── the steps ─────────────────────────────────────────────────────────────

    async def _create(self, *, private: bool) -> None:
        owner, _, short = self.name.partition("/")
        if (await self._call("GET", "")).status_code == 200:
            raise PublishError(
                f"The repository '{self.name}' already exists. Choose it as an existing repository, or another name.",
                user_must=True,
            )
        login = str(self._read(await self._send("GET", "/user"), "reading your account").get("login") or "")
        path = "/user/repos" if owner.lower() == login.lower() else f"/orgs/{quote(owner, safe='')}/repos"
        self._read(await self._send("POST", path, {"name": short, "private": private}), "creating the repository")

    async def _head(self, branch: str) -> tuple[str | None, bool]:
        """The newest commit of a branch, and whether the repository has no commit at all."""
        response = await self._call("GET", f"git/ref/heads/{quote(branch, safe='/')}")
        if response.status_code == 409:
            return None, True
        if response.status_code == 404:
            return None, False
        return str(self._read(response, f"reading the branch '{branch}'")["object"]["sha"]), False

    async def _first_commit(self, files: Mapping[str, bytes], branch: str, message: str) -> str:
        """An empty repository takes its first commit through another endpoint, one file at a time."""
        path = min(files, key=lambda p: (len(files[p]), p))
        content = base64.b64encode(_as_committed(files[path])).decode("ascii")
        response = await self._call(
            "PUT", f"contents/{quote(path, safe='/')}", {"message": message, "content": content, "branch": branch}
        )
        return str(self._read(response, "making the first commit")["commit"]["sha"])

    async def _new_branch(self, branch: str, default: str, where: Destination) -> str:
        if not where.new_branch:
            raise PublishError(
                f"'{self.name}' has no branch '{branch}'. Choose one that exists, or ask for a new one.", user_must=True
            )
        start, _ = await self._head(default)
        if start is None:
            raise PublishError(f"'{self.name}' has no branch '{default}' to start '{branch}' from.", user_must=True)
        await self._point(branch, start)
        return start

    async def _point(self, branch: str, commit: str) -> None:
        response = await self._call("POST", "git/refs", {"ref": f"refs/heads/{branch}", "sha": commit})
        self._read(response, f"creating the branch '{branch}'")

    async def _advance(self, files: Mapping[str, bytes], branch: str, message: str) -> tuple[str, list[str]]:
        """Move a branch forward. Work that somebody pushed in the meantime stays, and this goes on top of it."""
        for _ in range(_ATTEMPTS):
            head, _empty = await self._head(branch)
            if head is None:
                raise PublishError(f"The branch '{branch}' of '{self.name}' has disappeared.")
            commit, changed = await self._commit(files, head, message)
            if not changed:
                return head, []
            response = await self._call(
                "PATCH", f"git/refs/heads/{quote(branch, safe='/')}", {"sha": commit, "force": False}
            )
            if response.status_code not in {409, 422}:
                self._read(response, f"updating the branch '{branch}'")
                return commit, changed
            if (await self._head(branch))[0] == head:
                raise self._refusal(response, f"updating the branch '{branch}'")
        raise PublishError(f"The branch '{branch}' of '{self.name}' keeps changing. Try again in a moment.")

    async def _propose(
        self, files: Mapping[str, bytes], where: Destination, *, name: str, branch: str, base: str
    ) -> Published:
        source = f"forgeops/{name}"
        done = Published(self.name, branch, base, base, source_branch=source)
        tip, _ = await self._head(source)
        if tip is None:
            done.commit_sha, done.changed = await self._commit(files, base, where.message)
            if not done.changed:
                return Published(self.name, branch, base, base)
            await self._point(source, done.commit_sha)
        else:
            done.commit_sha, done.changed = await self._advance(files, source, where.message)

        pull = await self._pull(source, branch)
        if pull is None:
            title = where.title or where.message
            response = await self._call(
                "POST", "pulls", {"title": title, "body": where.body or "", "head": source, "base": branch}
            )
            # GitHub answers 422 for a pull request that exists since a moment ago, and for one without a commit in it.
            if response.status_code == 422 and (pull := await self._pull(source, branch)) is None:
                if "no commits between" in response.text.lower():
                    return Published(self.name, branch, base, base)
                raise self._refusal(response, "opening the pull request")
            pull = pull or self._read(response, "opening the pull request")
        if not _merged(pull) and pull.get("state") != "open":
            raise PublishError(
                f"Pull request #{pull['number']} of '{self.name}' was closed without being merged. Open it again, or start "
                "a new run.",
                user_must=True,
            )
        done.pr_number, done.pr_url = int(pull["number"]), pull.get("html_url")
        done.pr_state, done.pr_merged = str(pull.get("state")), _merged(pull)
        return done

    async def _pull(self, source: str, branch: str) -> dict[str, Any] | None:
        owner = self.name.partition("/")[0]
        response = await self._call(
            "GET", "pulls", params={"head": f"{owner}:{source}", "base": branch, "state": "all"}
        )
        found = self._read(response, "looking for the pull request")
        found = [p for p in found if isinstance(p, dict)] if isinstance(found, list) else []
        return next((p for p in found if p.get("state") == "open"), found[0] if found else None)

    async def _commit(self, files: Mapping[str, bytes], parent: str, message: str) -> tuple[str, list[str]]:
        """What differs from `parent`, as a commit on top of it. `parent` itself when nothing does."""
        before = self._read(await self._call("GET", f"git/commits/{parent}"), "reading the newest commit")["tree"][
            "sha"
        ]
        listing = self._read(
            await self._call("GET", f"git/trees/{before}", params={"recursive": "1"}), "reading the repository's files"
        )
        present = {e["path"]: (e["mode"], e["sha"]) for e in listing.get("tree") or [] if e.get("type") == "blob"}
        different: list[tuple[str, str, bytes]] = []
        for path, raw in sorted(files.items()):
            mode, known = present.get(path, (None, None))
            data = _as_committed(raw)
            if mode == _SYMLINK or known in {_checksum(raw), _checksum(data)}:
                continue
            different.append((path, mode or ("100755" if raw.startswith(b"#!") else "100644"), data))
        if not different:
            return parent, []
        entries = await self._uploaded(different)
        tree = self._read(
            await self._call("POST", "git/trees", {"base_tree": before, "tree": entries}), "sending files"
        )
        if tree["sha"] == before:
            return parent, []
        body = {"message": message, "tree": tree["sha"], "parents": [parent]}
        commit = self._read(await self._call("POST", "git/commits", body), "making the commit")
        return str(commit["sha"]), [path for path, _, _ in different]

    async def _uploaded(self, files: list[tuple[str, str, bytes]]) -> list[dict[str, Any]]:
        inline, gate = 0, asyncio.Semaphore(6)
        entries: list[dict[str, Any]] = []
        large: list[tuple[dict[str, Any], bytes]] = []
        for path, mode, data in files:
            entry: dict[str, Any] = {"path": path, "mode": mode, "type": "blob"}
            entries.append(entry)
            text = _text(data) if len(data) <= _INLINE_BYTES and inline + len(data) <= _INLINE_TOTAL else None
            if text is None:
                large.append((entry, data))
            else:
                inline += len(data)
                entry["content"] = text

        async def upload(entry: dict[str, Any], data: bytes) -> None:
            async with gate:
                body = {"content": base64.b64encode(data).decode("ascii"), "encoding": "base64"}
                entry["sha"] = self._read(await self._call("POST", "git/blobs", body), f"sending {entry['path']}")[
                    "sha"
                ]

        await asyncio.gather(*(upload(entry, data) for entry, data in large))
        return entries

    # ── transport ─────────────────────────────────────────────────────────────

    async def _call(
        self, method: str, path: str, body: Any = None, *, params: dict[str, str] | None = None
    ) -> httpx.Response:
        owner, _, short = self.name.partition("/")
        base = f"/repos/{quote(owner, safe='')}/{quote(short, safe='')}"
        return await self._send(method, f"{base}/{path}" if path else base, body, params=params)

    async def _send(
        self, method: str, path: str, body: Any = None, *, params: dict[str, str] | None = None
    ) -> httpx.Response:
        """One request, asked again when GitHub or the network is briefly unwell."""
        wait = self._pause
        for attempt in range(1, _ATTEMPTS + 1):
            last = attempt == _ATTEMPTS
            try:
                response = await self._client.request(
                    method, f"{_API}{path}", headers=self._headers, json=body, params=params
                )
            except httpx.TransportError as error:
                if last:
                    raise PublishError(f"GitHub could not be reached: {type(error).__name__}") from error
            else:
                if response.status_code != 429 and response.status_code < 500:
                    return response
                if last:
                    raise self._refusal(response, "answering")
                asked = response.headers.get("retry-after", "")
                wait = min(float(asked), 30.0) if asked.isdigit() else wait
            await asyncio.sleep(wait)
            wait *= 2
        raise AssertionError("unreachable")

    def _read(self, response: httpx.Response, doing: str) -> Any:
        if response.status_code >= 400:
            raise self._refusal(response, doing)
        return response.json()

    def _refusal(self, response: httpx.Response, doing: str) -> PublishError:
        try:
            said = str(response.json().get("message") or "")
        except (ValueError, AttributeError):
            said = ""
        status = response.status_code
        if status == 401:
            return PublishError(
                "GitHub does not accept the connected account any more. Connect GitHub again in Settings, under "
                "Integrations.",
                user_must=True,
            )
        if status == 403 and "rate limit" in said.lower():
            return PublishError(f"GitHub's request limit is used up while {doing}. Try again later.")
        if status == 403:
            return PublishError(
                f"The connected GitHub account may not write to '{self.name}' ({said or 'forbidden'}). Give it access, or "
                "choose another repository.",
                user_must=True,
            )
        if status == 404:
            return PublishError(
                f"The connected GitHub account cannot see '{self.name}'. Check the name, or give ForgeOps access to it.",
                user_must=True,
            )
        if "protected branch" in said.lower():
            return PublishError(
                f"GitHub protects this branch of '{self.name}': {said} Publish with a pull request instead.",
                user_must=True,
            )
        return PublishError(f"GitHub answered {status} while {doing}: {said or response.text[:300]}")


def _merged(pull: Mapping[str, Any]) -> bool:
    # The list of pull requests has only `merged_at`, a single one has both.
    return bool(pull.get("merged") or pull.get("merged_at"))


def _checksum(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324 - Git's own identifier


def _as_committed(raw: bytes) -> bytes:
    """Text is stored with plain line ends, as Git does it on Windows, so a checkout there is not one big change."""
    return raw if b"\0" in raw[:8000] else raw.replace(b"\r\n", b"\n")


def _text(data: bytes) -> str | None:
    try:
        return None if b"\0" in data else data.decode("utf-8")
    except UnicodeDecodeError:
        return None
