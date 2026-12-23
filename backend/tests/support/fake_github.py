# SPDX-License-Identifier: Apache-2.0
"""GitHub's Git Data, Contents and Pulls API, kept in memory. Only the network is substituted."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

import httpx


def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324 - this is what Git itself uses


class FakeGitHub:
    """One account with repositories. `on` runs a function before a request, to play somebody else at that moment."""

    def __init__(self, login: str = "me") -> None:
        self.login = login
        self.repositories: dict[str, dict[str, Any]] = {}
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, dict[str, tuple[str, str]]] = {}
        self.commits: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.on: dict[tuple[str, str], Callable[[], Any]] = {}

    # ── setting up ────────────────────────────────────────────────────────────

    def repository(self, name: str, files: dict[str, bytes] | None = None, *, push: bool = True) -> dict[str, Any]:
        repo = {"full_name": name, "default_branch": "main", "refs": {}, "pulls": [], "push": push}
        self.repositories[name.lower()] = repo
        if files is not None:
            repo["refs"]["main"] = self.commit({p: ("100644", self.blob(b)) for p, b in files.items()}, "start", [])
        return repo

    def blob(self, data: bytes) -> str:
        sha = blob_sha(data)
        self.blobs[sha] = data
        return sha

    def commit(self, tree: dict[str, tuple[str, str]], message: str, parents: list[str]) -> str:
        tree_sha = hashlib.sha1(json.dumps(sorted(tree.items())).encode()).hexdigest()  # noqa: S324
        self.trees[tree_sha] = dict(tree)
        sha = hashlib.sha1(f"{tree_sha}{message}{parents}{len(self.commits)}".encode()).hexdigest()  # noqa: S324
        self.commits[sha] = {"tree": tree_sha, "message": message, "parents": parents}
        return sha

    def push(self, name: str, path: str, data: bytes, branch: str = "main") -> str:
        """Somebody else's commit."""
        repo = self.repositories[name.lower()]
        head = repo["refs"][branch]
        tree = {**self.trees[self.commits[head]["tree"]], path: ("100644", self.blob(data))}
        repo["refs"][branch] = self.commit(tree, "somebody else", [head])
        return str(repo["refs"][branch])

    def files(self, name: str, branch: str = "main") -> dict[str, bytes]:
        head = self.repositories[name.lower()]["refs"][branch]
        return {p: self.blobs[s] for p, (_, s) in self.trees[self.commits[head]["tree"]].items()}

    def modes(self, name: str, branch: str = "main") -> dict[str, str]:
        head = self.repositories[name.lower()]["refs"][branch]
        return {p: m for p, (m, _) in self.trees[self.commits[head]["tree"]].items()}

    def ancestors(self, sha: str) -> list[str]:
        seen, waiting = [], [sha]
        while waiting:
            sha = waiting.pop(0)
            if sha not in seen:
                seen.append(sha)
                waiting += self.commits[sha]["parents"]
        return seen

    # ── the API ───────────────────────────────────────────────────────────────

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        for (method, pattern), action in list(self.on.items()):
            if method == request.method and re.search(pattern, path):
                del self.on[(method, pattern)]
                if isinstance(answer := action(), httpx.Response):
                    return answer
        if request.headers.get("authorization") != "Bear" + "er good":
            return self._no(401, "Bad credentials")
        body = json.loads(request.content) if request.content else {}
        if path == "/user":
            return httpx.Response(200, json={"login": self.login})
        if path == "/user/repos" or path.startswith("/orgs/"):
            name = f"{self.login if path == '/user/repos' else path.split('/')[2]}/{body['name']}"
            if name.lower() in self.repositories:
                return self._no(422, "Repository creation failed.")
            self.repository(name)["private"] = body["private"]
            assert not body.get("auto_init"), "a generated README is a file nobody asked for"
            return httpx.Response(201, json=self._shown(name))
        found = re.fullmatch(r"/repos/([^/]+/[^/]+)(?:/(.*))?", path)
        assert found, path
        name, rest = found.group(1), found.group(2) or ""
        repo = self.repositories.get(name.lower())
        if repo is None:
            return self._no(404, "Not Found")
        if request.method != "GET" and not repo["push"]:
            return self._no(403, "Resource not accessible by integration")
        return self._answer(request, repo, name, rest, body)

    def _answer(self, request: httpx.Request, repo: dict[str, Any], name: str, rest: str, body: Any) -> httpx.Response:
        empty = not repo["refs"]
        method = request.method
        if rest == "":
            return httpx.Response(200, json=self._shown(name))
        if found := re.fullmatch(r"contents/(.+)", rest):
            assert method == "PUT" and empty, "the contents API is only for the first commit"
            tree = {found.group(1): ("100644", self.blob(base64.b64decode(body["content"])))}
            repo["refs"][body["branch"]] = self.commit(tree, body["message"], [])
            return httpx.Response(201, json={"commit": {"sha": repo["refs"][body["branch"]]}})
        if empty and rest.startswith("git/"):
            return self._no(409, "Git Repository is empty.")
        if found := re.fullmatch(r"git/ref/heads/(.+)", rest):
            sha = repo["refs"].get(found.group(1))
            return httpx.Response(200, json={"object": {"sha": sha}}) if sha else self._no(404, "Not Found")
        if rest == "git/refs":
            branch = body["ref"].removeprefix("refs/heads/")
            if branch in repo["refs"]:
                return self._no(422, "Reference already exists")
            repo["refs"][branch] = body["sha"]
            return httpx.Response(201, json={"object": {"sha": body["sha"]}})
        if found := re.fullmatch(r"git/refs/heads/(.+)", rest):
            assert body["force"] is False, "nobody's work is overwritten"
            if repo["refs"][found.group(1)] not in self.ancestors(body["sha"]):
                return self._no(422, "Update is not a fast forward")
            repo["refs"][found.group(1)] = body["sha"]
            return httpx.Response(200, json={"object": {"sha": body["sha"]}})
        if found := re.fullmatch(r"git/commits/(\w+)", rest):
            return httpx.Response(200, json={"sha": found[1], "tree": {"sha": self.commits[found[1]]["tree"]}})
        if rest == "git/commits":
            sha = self.commit(self.trees[body["tree"]], body["message"], body["parents"])
            return httpx.Response(201, json={"sha": sha})
        if rest == "git/blobs":
            return httpx.Response(201, json={"sha": self.blob(base64.b64decode(body["content"]))})
        if found := re.fullmatch(r"git/trees/(\w+)", rest):
            entries = [
                {"path": p, "mode": m, "type": "blob", "sha": s} for p, (m, s) in self.trees[found.group(1)].items()
            ]
            return httpx.Response(200, json={"sha": found.group(1), "tree": entries, "truncated": False})
        if rest == "git/trees":
            tree = dict(self.trees[body["base_tree"]])
            for item in body["tree"]:
                sha = item.get("sha") or self.blob(item["content"].encode())
                tree[item["path"]] = (item["mode"], sha)
            return httpx.Response(201, json={"sha": self.commits[self.commit(tree, "", [])]["tree"]})
        if found := re.fullmatch(r"compare/(.+)\.\.\.(.+)", rest):
            base, head = (repo["refs"].get(x, x) for x in found.groups())
            behind = [c for c in self.ancestors(base) if c not in self.ancestors(head)]
            ahead = [c for c in self.ancestors(head) if c not in self.ancestors(base)]
            status = "diverged" if ahead and behind else "ahead" if ahead else "behind" if behind else "identical"
            return httpx.Response(200, json={"status": status, "ahead_by": len(ahead), "behind_by": len(behind)})
        if rest == "pulls" and method == "GET":
            head = request.url.params["head"].split(":", 1)[1]
            shown = [
                p for p in repo["pulls"] if p["head"]["ref"] == head and p["base"]["ref"] == request.url.params["base"]
            ]
            return httpx.Response(200, json=shown)
        if rest == "pulls":
            if repo["refs"][body["head"]] in self.ancestors(repo["refs"][body["base"]]):
                return self._no(422, "No commits between main and that branch")
            number = len(repo["pulls"]) + 1
            pull = {
                "number": number,
                "html_url": f"https://github.com/{name}/pull/{number}",
                "state": "open",
                "merged": False,
                "title": body["title"],
                "body": body["body"],
                "head": {"ref": body["head"], "sha": repo["refs"][body["head"]]},
                "base": {"ref": body["base"]},
            }
            repo["pulls"].append(pull)
            return httpx.Response(201, json=pull)
        if found := re.fullmatch(r"pulls/(\d+)", rest):
            pull = repo["pulls"][int(found.group(1)) - 1]
            return httpx.Response(
                200, json={**pull, "head": {**pull["head"], "sha": repo["refs"][pull["head"]["ref"]]}}
            )
        raise AssertionError(f"nothing answers {method} {rest}")

    def _shown(self, name: str) -> dict[str, Any]:
        repo = self.repositories[name.lower()]
        return {
            "full_name": repo["full_name"],
            "default_branch": repo["default_branch"],
            "html_url": f"https://github.com/{repo['full_name']}",
            "permissions": {"push": repo["push"]},
        }

    @staticmethod
    def _no(status: int, message: str) -> httpx.Response:
        return httpx.Response(status, json={"message": message})
