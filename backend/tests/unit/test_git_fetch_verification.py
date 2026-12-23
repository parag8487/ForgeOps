# SPDX-License-Identifier: Apache-2.0
"""A clone reports success only when what was fetched is really there.

Runs real `git` against a disposable bare repository in a temp directory: no network, and nothing of the user's touched.
What is published to GitHub is proved in `test_github_publish.py`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from src.deployments.autonomous_source import clone_repository_to_workspace

from tests.synthetic_secrets import SYNTHETIC_MARKER

pytestmark = pytest.mark.asyncio

#: A fake installation token, assembled so no source line carries the shape (tests/synthetic_secrets.py).
_TOKEN = "gh" + "s_" + SYNTHETIC_MARKER


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def bare_repo(tmp_path: Path) -> tuple[Path, str]:
    """A bare repository with one commit on `main`, and that commit's SHA."""
    work = tmp_path / "seed"
    work.mkdir()
    _git("init", "-b", "main", cwd=work)
    _git("config", "user.email", "test@forgeops.invalid", cwd=work)
    _git("config", "user.name", "test", cwd=work)
    (work / "README.md").write_text("hello\n", encoding="utf-8")
    _git("add", "README.md", cwd=work)
    _git("commit", "-m", "seed", cwd=work)
    bare = tmp_path / "remote.git"
    _git("clone", "--bare", str(work), str(bare), cwd=tmp_path)
    return bare, _git("rev-parse", "HEAD", cwd=work)


def _target(tmp_path: Path, name: str) -> Path:
    # Created first: `resolve_workspace_path` maps a NOT-YET-EXISTING Windows path to its container mount
    # form (`/c/...`), which on a Windows host is a different directory. An existing one resolves to itself.
    target = tmp_path / name
    target.mkdir()
    return target


class TestFetchIsVerified:
    async def test_the_fetched_sha_is_the_remote_branch_head(self, bare_repo: tuple[Path, str], tmp_path: Path) -> None:
        bare, head = bare_repo
        ok, sha, err = await clone_repository_to_workspace(
            repo_full_name="", clone_url=bare.as_uri(), target_path=_target(tmp_path, "ws"), branch="main"
        )
        assert (ok, err) == (True, None)
        assert sha == head

    async def test_a_missing_branch_fails_with_the_real_reason(
        self, bare_repo: tuple[Path, str], tmp_path: Path
    ) -> None:
        bare, _ = bare_repo
        ok, sha, err = await clone_repository_to_workspace(
            repo_full_name="", clone_url=bare.as_uri(), target_path=_target(tmp_path, "ws2"), branch="does-not-exist"
        )
        assert ok is False and sha is None
        assert "exit code" in (err or "")

    async def test_no_credential_is_left_in_the_checkout(self, bare_repo: tuple[Path, str], tmp_path: Path) -> None:
        bare, _ = bare_repo
        target = _target(tmp_path, "ws3")
        ok, _sha, _err = await clone_repository_to_workspace(
            repo_full_name="",
            clone_url=bare.as_uri(),
            target_path=target,
            branch="main",
            github_token=_TOKEN,
        )
        assert ok
        config = (target / ".git" / "config").read_text(encoding="utf-8")
        assert _TOKEN not in config
        assert "x-access-token" not in config


# ── push ──────────────────────────────────────────────────────────────────────
