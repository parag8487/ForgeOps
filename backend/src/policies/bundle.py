# SPDX-License-Identifier: Apache-2.0
"""The bundle every agent holds: ForgeOps' own rules, exactly as the files in `policies/agent` have them.

An agent checks each command against it a second time, and refuses everything while it has none. The rules an organisation
writes itself are not in it. The server decides about those, and they change without anything being published.

There is one bundle for the whole installation. OPA reads the same files on the server, so a version of ForgeOps that comes
with other rules publishes them when it starts.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import logging
import tarfile
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from src.core.errors import problem

from .models import PolicyBundle

logger = logging.getLogger(__name__)


class PolicyBundleService:
    """Makes the bundle and says which one counts.

    Its digest is made of a canonical archive (sorted, without times and owners), so the same rules always have the same
    digest, wherever they are packed.
    """

    def __init__(self, session: AsyncSession, agent_policies_dir: Path) -> None:
        self._session = session
        self._folder = agent_policies_dir

    async def active_digest(self) -> str:
        found = await self._session.execute(
            select(PolicyBundle.digest).where(PolicyBundle.active.is_(True), PolicyBundle.project_id.is_(None)).limit(1)
        )
        return found.scalar() or ""

    def build(self) -> PolicyBundle:
        rules = {
            path.name: path.read_bytes()
            for path in self._folder.glob("*.rego")
            if path.is_file() and not path.name.endswith("_test.rego")
        }
        if not rules:
            # An agent that gets a bundle without rules refuses everything it is asked to do, and says only that a
            # document is undefined. So it is never published.
            raise problem(
                "dependency-unavailable",
                detail=f"There are no policy rules in {self._folder}, so nothing was published. "
                "Point AGENT_POLICIES_DIR at the folder policies/agent of ForgeOps.",
            )
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tar:
            for name, content in sorted(rules.items()):
                member = tarfile.TarInfo(name=name)
                member.size, member.mode = len(content), 0o644
                tar.addfile(member, io.BytesIO(content))
        packed = io.BytesIO()
        with gzip.GzipFile(fileobj=packed, mode="wb", mtime=0) as gz:
            gz.write(archive.getvalue())
        body = packed.getvalue()
        return PolicyBundle(digest=f"sha256:{hashlib.sha256(body).hexdigest()}", bundle=body, project_id=None)

    async def publish(self, bundle: PolicyBundle) -> None:
        """Make this the one that counts. Publishing the same rules again is fine and changes nothing.

        The one before it stays, switched off: an agent that still holds it can be explained. It goes first, because the
        database allows one active bundle only.
        """
        known = (
            await self._session.execute(select(PolicyBundle).where(PolicyBundle.digest == bundle.digest))
        ).scalar_one_or_none()
        await self._session.execute(update(PolicyBundle).where(PolicyBundle.active.is_(True)).values(active=False))
        counts = known or bundle
        counts.project_id, counts.active = None, True
        if known is None:
            self._session.add(bundle)
        await self._session.commit()


async def publish_own_rules(sessionmaker: Any, agent_policies_dir: Path) -> str | None:
    """Publish the rules this version of ForgeOps comes with, unless they are published already.

    Without a bundle every change is refused, and only at the very end, when all the files have been written. Where somebody
    has switched every bundle off, that is left as it is: it may be their decision.
    """
    async with sessionmaker() as session:
        service = PolicyBundleService(session, agent_policies_dir)
        bundle = service.build()
        digest, active = str(bundle.digest), await service.active_digest()
        ever = (await session.execute(select(PolicyBundle.id).limit(1))).first() is not None
        if active == digest or (ever and not active):
            return None
        try:
            await service.publish(bundle)
        except IntegrityError:
            return None  # another process of this installation started at the same moment, and was first
        return digest


async def ensure_own_rules(sessionmaker: Any, agent_policies_dir: Path, *, retry_seconds: float = 15.0) -> None:
    """Keep trying until it is known that they are published. The database may still be starting, or being migrated."""
    failed = ""
    while True:
        try:
            if digest := await publish_own_rules(sessionmaker, agent_policies_dir):
                logger.info("policies: published ForgeOps' own rules, %s", digest)
            return
        except Exception as error:  # noqa: BLE001 - reported, and tried again: a start must not depend on this
            said = getattr(getattr(error, "problem", None), "detail", None) or f"{type(error).__name__}: {error}"
            reason = str(said).splitlines()[0]
            if reason != failed:
                logger.warning("policies: ForgeOps' own rules could not be published yet: %s", reason)
                failed = reason
        await asyncio.sleep(retry_seconds)
