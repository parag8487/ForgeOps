# SPDX-License-Identifier: Apache-2.0
"""The bundle an agent holds: ForgeOps' own rules, packed the same way every time."""

from __future__ import annotations

import gzip
import io
import tarfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.policies.bundle import PolicyBundle, PolicyBundleService

RULES = Path(__file__).resolve().parents[3] / "policies" / "agent"


def test_the_same_rules_always_have_the_same_digest() -> None:
    service = PolicyBundleService(MagicMock(), RULES)
    one, two = service.build(), service.build()
    assert one.digest == two.digest and one.digest.startswith("sha256:")
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(one.bundle))) as archive:
        members = archive.getmembers()
    names = [member.name for member in members]
    assert names == sorted(names) and "governance.rego" in names
    assert not [name for name in names if name.endswith("_test.rego")]
    assert {(m.mtime, m.uid, m.gid, m.uname, m.gname, m.mode) for m in members} == {(0, 0, 0, "", "", 0o644)}


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [None, PolicyBundle(digest="sha256:6", bundle=b"tar", active=False)])
async def test_publishing_again_is_not_an_error(known: PolicyBundle | None) -> None:
    """The digest is made of the content and is unique, so inserting the same rules a second time would fail."""
    session = AsyncMock()
    session.add = MagicMock()
    session.execute.return_value = MagicMock(scalar_one_or_none=MagicMock(return_value=known))
    bundle = PolicyBundle(digest="sha256:6", bundle=b"tar")
    await PolicyBundleService(session, RULES).publish(bundle)
    assert session.add.call_count == (1 if known is None else 0)
    assert (known or bundle).active is True and (known or bundle).project_id is None
