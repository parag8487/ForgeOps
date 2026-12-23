# SPDX-License-Identifier: Apache-2.0
"""A new installation has its rules from the start, and a bundle never goes out without any.

An agent that has no bundle, or one without rules, refuses everything. The user learns that at the very end, after the
files were planned, written and approved, from a message that names neither.
"""

from __future__ import annotations

import asyncio
import gzip
import io
import shutil
import tarfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from src.core.config import get_settings, load_project_dotenv
from src.core.errors import ProblemException
from src.main import create_app
from src.policies.bundle import PolicyBundleService, ensure_own_rules, publish_own_rules
from src.projects.models import Project  # noqa: F401 - the bundles' foreign key is resolved through its mapper

from .production_app import apply_committed_baseline_env, real_app_lifespan

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]

RULES = Path(__file__).resolve().parents[3] / "policies" / "agent"


async def _published(sessions: Any) -> list[tuple[bool, set[str]]]:
    async with sessions() as session:
        rows = (await session.execute(text("SELECT active, bundle FROM policy_bundles ORDER BY created_at"))).all()
    found = []
    for active, body in rows:
        with tarfile.open(fileobj=io.BytesIO(gzip.decompress(bytes(body)))) as archive:
            found.append((bool(active), set(archive.getnames())))
    return found


@pytest.fixture
async def nothing_published(sessions: Any) -> AsyncIterator[Any]:
    async def clear() -> None:
        async with sessions() as session:
            await session.execute(text("DELETE FROM policy_bundles"))
            await session.commit()

    await clear()
    yield sessions
    await clear()  # an active bundle for everybody would be in the way of every test that publishes its own


async def test_the_rules_are_published_and_an_operators_choice_is_kept(nothing_published: Any, tmp_path: Path) -> None:
    digest = await publish_own_rules(nothing_published, RULES)
    assert digest and digest.startswith("sha256:")
    [(active, names)] = await _published(nothing_published)
    assert active and {"governance.rego", "paths.rego", "added.rego"} <= names
    assert not [name for name in names if name.endswith("_test.rego")], "an agent has no use for the rules' own tests"
    assert await publish_own_rules(nothing_published, RULES) is None, "the same rules are not published twice"

    # A newer ForgeOps comes with other rules. The server's OPA reads them from the same files, so the agents need them too.
    newer = tmp_path / "newer"
    shutil.copytree(RULES, newer)
    (newer / "extra.rego").write_text("package forgeops.extra\n")
    assert await publish_own_rules(nothing_published, newer) not in (None, digest)
    assert [active for active, _ in await _published(nothing_published)] == [False, True]
    assert await publish_own_rules(nothing_published, RULES) == digest, "and an older one brings its own back"

    async with nothing_published() as session:
        await session.execute(text("UPDATE policy_bundles SET active = false"))
        await session.commit()
    assert await publish_own_rules(nothing_published, RULES) is None, "switched off is a decision, not a gap"
    assert [active for active, _ in await _published(nothing_published)] == [False, False]


async def test_a_bundle_without_rules_is_never_published(nothing_published: Any, tmp_path: Path) -> None:
    async with nothing_published() as session:
        with pytest.raises(ProblemException) as refused:
            await PolicyBundleService(session, tmp_path / "missing").build()
    assert "AGENT_POLICIES_DIR" in str(refused.value.problem.detail)

    waiting = asyncio.create_task(ensure_own_rules(nothing_published, tmp_path / "missing", retry_seconds=0.01))
    await asyncio.sleep(0.2)
    assert not waiting.done(), "it goes on trying, because the folder may be mounted late"
    waiting.cancel()
    assert await _published(nothing_published) == []


async def test_the_app_publishes_them_when_it_starts(
    nothing_published: Any, monkeypatch: pytest.MonkeyPatch, schema_at_head: str
) -> None:
    apply_committed_baseline_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", schema_at_head)
    monkeypatch.setenv("PUBLISH_FIRST_POLICY_BUNDLE", "true")
    async with real_app_lifespan(create_app()):
        for _ in range(100):
            if found := await _published(nothing_published):
                break
            await asyncio.sleep(0.1)
    assert found and found[0][0] and "governance.rego" in found[0][1]


async def test_the_rules_are_found_from_where_the_backend_runs() -> None:
    """`backend/` in a checkout, `/app` in the container. The shipped compose file mounts them there."""
    settings = get_settings(load_project_dotenv((".env.example",)))
    assert settings.agent_policies_dir.resolve() == RULES
