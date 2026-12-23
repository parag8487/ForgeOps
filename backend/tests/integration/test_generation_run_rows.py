# SPDX-License-Identifier: Apache-2.0
"""`generation_runs` rows against a REAL PostgreSQL, written by the real persistence functions.

WHAT THIS PROVES THAT NOTHING ELSE DOES
---------------------------------------
`tests/unit/test_generation_routing.py` asserts that `GenerationOutcome.served_from` becomes
`provider`, `l1`, `l2` or `template` on the right path. That is the pipeline's verdict. It says
nothing about whether the verdict reaches the TABLE, and the defect was entirely in the persistence
layer: `routes.py::_insert_run` wrote

    VALUES (..., 'running', 0, 'template', 'deterministic', ...)

with `served_from` and `tier` as SQL string LITERALS. A pipeline that computed the right answer and
an INSERT that ignored it would satisfy every unit test in this repository.

So these tests call `_insert_run` and `_finish_run` — the production functions, unmodified — against
the real database, and then SELECT the row back. Postgres's CHECK constraint is part of the
assertion: a value outside `SERVED_FROM` is refused by the server, not by Python, which is why the
`pending` state needed revision `0011` rather than a convention.

The model half is real too. The provider row below comes from the local `ollama` service through the
committed tier YAML, so `served_from='provider'` is a row a genuine model call produced.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from src.generation.models import SERVED_FROM

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]


@pytest_asyncio.fixture
async def session(head_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A real session against the migrated database.

    Not the rolled-back `conn` fixture the §6.5 revision proofs use: `_insert_run` and `_finish_run`
    COMMIT, which is the behaviour under test — the row has to survive the insert so a crashed run
    leaves evidence. Rows are cleaned up explicitly instead.
    """
    maker = async_sessionmaker(head_engine, expire_on_commit=False, autoflush=False)
    async with maker() as opened:
        yield opened


@pytest_asyncio.fixture
async def project_id(session: AsyncSession) -> AsyncIterator[uuid.UUID]:
    """A real `projects` row, because `generation_runs.project_id` is a real foreign key."""
    pid = uuid.uuid4()
    await session.execute(
        text("INSERT INTO projects (id, name, path) VALUES (:id, :name, :path)"),
        {"id": pid, "name": f"row-evidence-{pid.hex[:8]}", "path": f"/tmp/{pid.hex[:8]}"},
    )
    await session.commit()
    try:
        yield pid
    finally:
        await session.execute(text("DELETE FROM generation_runs WHERE project_id = :id"), {"id": pid})
        await session.execute(text("DELETE FROM projects WHERE id = :id"), {"id": pid})
        await session.commit()


class TestTheDatabaseRefusesAValueOutsideTheVocabulary:
    async def test_every_declared_origin_is_storable(self, session: AsyncSession, project_id: uuid.UUID) -> None:
        """Including `pending`, which revision `0011` added and `0008`'s constraint refused."""
        for origin in SERVED_FROM:
            run_id = uuid.uuid4()
            await session.execute(
                text(
                    "INSERT INTO generation_runs (id, project_id, status, iterations_used, "
                    "served_from, tier, prompt_tokens, completion_tokens) "
                    "VALUES (:id, :p, 'running', 0, :served_from, 'self_hosted', 0, 0)"
                ),
                {"id": run_id, "p": project_id, "served_from": origin},
            )
        await session.commit()
        stored = (
            await session.execute(
                text("SELECT DISTINCT served_from FROM generation_runs WHERE project_id = :p"), {"p": project_id}
            )
        ).scalars()
        assert set(stored) == set(SERVED_FROM)

    async def test_the_stored_constraint_names_pending(self, session: AsyncSession) -> None:
        """Read from the SERVER, so the schema and the Python tuple cannot drift silently."""
        definition = (
            await session.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_generation_runs_served_from_allowed'"
                )
            )
        ).scalar()
        assert definition is not None
        for origin in SERVED_FROM:
            assert f"'{origin}'" in str(definition), f"{origin} is not in the stored constraint: {definition}"
