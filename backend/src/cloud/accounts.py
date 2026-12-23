# SPDX-License-Identifier: Apache-2.0
"""Cloud accounts: who may use one, how the agent signs in to it, and what was seen there.

THE SERVER NEVER TALKS TO AWS. The agent does, from the user's computer, with a login that is usually already there. So for
two of the three kinds nothing secret is stored at all, and what is stored for the third, an access key, is sealed and joins
a command in the moment it is signed.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth.principal import Principal
from ..core.deployed import RUNS_IN_AWS
from ..core.errors import problem

#: The profile a sign-in started from ForgeOps is kept in. The same name as `cloud.OwnProfile` in the agent.
OWN_PROFILE: Final = "forgeops"
_LABEL: Final = b"forgeops-cloud-login-v1"
_NONCE: Final = 12
_REGION: Final = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
_COLUMNS: Final = (
    "id, tenant_id, created_by, provider, name, kind, profile, role_arn, external_id, access_key_id, account, region, "
    "state_bucket, state_region, seen, seen_at::text AS seen_at, problem, created_at::text AS created_at"
)


@dataclass(frozen=True, slots=True)
class Account:
    id: uuid.UUID
    tenant_id: uuid.UUID | None
    created_by: uuid.UUID | None
    provider: str
    name: str
    kind: str
    profile: str | None
    role_arn: str | None
    external_id: str | None
    access_key_id: str | None
    account: str
    region: str | None
    state_bucket: str | None
    state_region: str | None
    seen: dict[str, Any] | None
    seen_at: str | None
    problem: str | None
    created_at: str | None

    @property
    def state_gone(self) -> bool:
        """The last look at the account did not find the bucket that is remembered. Somebody has deleted it."""
        seen = self.seen or {}
        return bool(self.state_bucket) and seen.get("state_bucket") == self.state_bucket and not seen.get("state_ready")


#: The same as `Account.state_gone`, for a statement.
_GONE: Final = "coalesce(seen->>'state_bucket' = state_bucket AND seen->>'state_ready' = 'false', false)"


def _account(row: Mapping[str, Any]) -> Account:
    return Account(**{name: row[name] for name in Account.__dataclass_fields__})


def checked_region(region: str | None) -> str | None:
    """A region name, or None. Whether it exists is AWS's to say; that it is no option of a command is checked here."""
    region = (region or "").strip().lower()
    if region and not _REGION.match(region):
        raise problem("cloud-invalid", detail=f"{region!r} is not the name of an AWS region, such as eu-central-1.")
    return region or None


class CloudAccounts:
    """Reads and writes `cloud_accounts`, and is what a command's login comes from (`governance.chokepoint.CloudLogins`)."""

    def __init__(self, *, pepper: str) -> None:
        if not pepper:
            raise ValueError("a cloud login is sealed with a key made from ENVELOPE_PEPPER, which is empty")
        self._key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_LABEL).derive(pepper.encode())

    def _seal(self, secret: Mapping[str, str], *, account_id: uuid.UUID) -> bytes:
        nonce = os.urandom(_NONCE)
        return nonce + AESGCM(self._key).encrypt(nonce, json.dumps(dict(secret)).encode(), account_id.bytes)

    def _open(self, sealed: bytes, *, account_id: uuid.UUID) -> dict[str, str]:
        raw = bytes(sealed)
        try:
            return dict(json.loads(AESGCM(self._key).decrypt(raw[:_NONCE], raw[_NONCE:], account_id.bytes)))
        except Exception as exc:  # noqa: BLE001 - which of the ways it failed is nobody's business
            raise problem("cloud-invalid", detail="The stored access key could not be opened. Enter it again.") from exc

    # ── whose they are ─────────────────────────────────────────────────────────

    async def visible(self, session: AsyncSession, *, principal: Principal) -> list[Account]:
        """The caller's own accounts and those of their organisation."""
        rows = await session.execute(
            text(
                f"SELECT {_COLUMNS} FROM cloud_accounts "  # noqa: S608
                "WHERE created_by = :user OR (tenant_id IS NOT NULL AND tenant_id = CAST(:tenant AS uuid)) "
                "ORDER BY created_at"
            ),
            {"user": principal.user_id, "tenant": principal.tenant_id},
        )
        return [_account(row) for row in rows.mappings()]

    async def read(self, session: AsyncSession, *, account_id: uuid.UUID, principal: Principal) -> Account:
        for one in await self.visible(session, principal=principal):
            if one.id == account_id:
                return one
        # The same answer for one that is somebody else's and one that was never there.
        raise problem("cloud-absent", detail="There is no such cloud account.")

    # ── writing ────────────────────────────────────────────────────────────────

    async def add(
        self,
        session: AsyncSession,
        *,
        principal: Principal,
        kind: str,
        profile: str | None = None,
        role_arn: str | None = None,
        external_id: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        session_token: str | None = None,
        region: str | None = None,
    ) -> uuid.UUID:
        """Keep a login that has not been tried yet. Whoever adds one looks at the account next, or removes it again."""
        account_id = uuid.uuid4()
        sealed = None
        if kind == "key":
            if not access_key_id or not secret_access_key:
                raise problem("cloud-invalid", detail="An access key has two parts, and both are needed.")
            secret = {"secret_access_key": secret_access_key.strip(), "session_token": (session_token or "").strip()}
            sealed = self._seal(secret, account_id=account_id)
        await session.execute(
            text(
                "INSERT INTO cloud_accounts (id, tenant_id, created_by, provider, name, kind, profile, role_arn, external_id, "
                "access_key_id, sealed, region) VALUES (:id, :tenant, :user, 'aws', '', :kind, :profile, :role, :external, "
                ":key, :sealed, :region)"
            ),
            {
                "id": account_id,
                "tenant": principal.tenant_id,
                "user": principal.user_id,
                "kind": kind,
                "profile": OWN_PROFILE if kind == "browser" else profile if kind == "profile" else None,
                "role": (role_arn or "").strip() or None,
                "external": (external_id or "").strip() or None,
                "key": access_key_id.strip() if kind == "key" and access_key_id else None,
                "sealed": sealed,
                "region": checked_region(region),
            },
        )
        return account_id

    async def remember(
        self, session: AsyncSession, *, account_id: uuid.UUID, seen: Mapping[str, Any], name: str | None = None
    ) -> None:
        """Keep what the agent saw. Connecting the same AWS account again only changes how to sign in to it."""
        number = str(seen.get("account") or "")
        row = (
            await session.execute(
                text("SELECT tenant_id, created_by, account FROM cloud_accounts WHERE id = :id"), {"id": account_id}
            )
        ).one()
        if row.account and number != row.account:
            raise problem(
                "cloud-invalid",
                detail=f"This login belongs to the AWS account {number}, and this is the account {row.account}. Connect the other one separately.",
            )
        before = (
            await session.execute(
                text(
                    "SELECT id, name, region, state_bucket, state_region FROM cloud_accounts WHERE account = :number AND id <> :id "
                    "AND (created_by = :user OR (tenant_id IS NOT NULL AND tenant_id = CAST(:tenant AS uuid))) LIMIT 1"
                ),
                {"number": number, "id": account_id, "user": row.created_by, "tenant": row.tenant_id},
            )
        ).first()
        if before is not None:
            await session.execute(
                text("UPDATE environments SET cloud_account_id = :new WHERE cloud_account_id = :old"),
                {"new": account_id, "old": before.id},
            )
            await session.execute(text("DELETE FROM cloud_accounts WHERE id = :old"), {"old": before.id})
        ready = bool(seen.get("state_ready"))
        await session.execute(
            text(
                "UPDATE cloud_accounts SET account = :number, seen = CAST(:seen AS jsonb), seen_at = now(), problem = NULL, "
                "name = coalesce(nullif(:name, ''), nullif(name, ''), :fallback), region = coalesce(region, :region), "
                "state_bucket = coalesce(:bucket, state_bucket), state_region = coalesce(:bucket_region, state_region), "
                "updated_at = now() WHERE id = :id"
            ),
            {
                "id": account_id,
                "number": number,
                "seen": json.dumps(dict(seen)),
                "name": name or (before.name if before else ""),
                "fallback": f"AWS {number}",
                "region": (before.region if before else None)
                or (str(seen.get("region") or "") if seen.get("region_from") == "login" else None),
                "bucket": before.state_bucket
                if before and before.state_bucket
                else str(seen.get("state_bucket"))
                if ready
                else None,
                "bucket_region": before.state_region
                if before and before.state_bucket
                else str(seen.get("region"))
                if ready
                else None,
            },
        )

    async def failed(self, session: AsyncSession, *, account_id: uuid.UUID, why: str) -> None:
        await session.execute(
            text("UPDATE cloud_accounts SET problem = :why, updated_at = now() WHERE id = :id"),
            {"id": account_id, "why": why[:2000]},
        )

    async def change(
        self, session: AsyncSession, *, account_id: uuid.UUID, name: str | None, region: str | None
    ) -> None:
        await session.execute(
            text(
                "UPDATE cloud_accounts SET name = coalesce(nullif(:name, ''), name), region = coalesce(:region, region), "
                "updated_at = now() WHERE id = :id"
            ),
            {"id": account_id, "name": (name or "").strip()[:120], "region": checked_region(region)},
        )

    async def prepared(
        self, session: AsyncSession, *, account_id: uuid.UUID, state_bucket: str, state_region: str
    ) -> None:
        """The bucket for the state is there. There is one for the whole account, wherever a project runs in it, and another
        one only takes its place when it is gone."""
        await session.execute(
            text(
                f"UPDATE cloud_accounts SET state_bucket = CASE WHEN {_GONE} THEN :bucket ELSE coalesce(state_bucket, :bucket) END, "
                f"state_region = CASE WHEN {_GONE} THEN :region ELSE coalesce(state_region, :region) END, "
                "seen = coalesce(seen, '{}'::jsonb) || jsonb_build_object('state_bucket', CAST(:bucket AS text), 'state_ready', true), "
                "updated_at = now() WHERE id = :id"
            ),
            {"id": account_id, "bucket": state_bucket, "region": state_region},
        )

    async def used_by(self, session: AsyncSession, *, account_id: uuid.UUID) -> list[str]:
        """The environments that run something in this account, by project and name."""
        rows = await session.execute(
            text(
                "SELECT p.name || ' / ' || e.name FROM environments e JOIN projects p ON p.id = e.project_id "
                "WHERE e.cloud_account_id = :id ORDER BY 1"
            ),
            {"id": account_id},
        )
        return [str(name) for name in rows.scalars()]

    async def remove(self, session: AsyncSession, *, account_id: uuid.UUID) -> None:
        await session.execute(text("DELETE FROM cloud_accounts WHERE id = :id"), {"id": account_id})

    # ── where an environment is ────────────────────────────────────────────────

    async def place(
        self, session: AsyncSession, *, environment_id: uuid.UUID, account_id: uuid.UUID, region: str
    ) -> None:
        """Say where an environment runs. Moving one that already runs somewhere would leave the first copy behind."""
        row = (
            await session.execute(
                text(
                    f"SELECT e.cloud_account_id, e.cloud_region, {RUNS_IN_AWS} AS running "  # noqa: S608
                    "FROM environments e WHERE e.id = :id"
                ),
                {"id": environment_id},
            )
        ).one()
        wanted = checked_region(region)
        if row.running and (row.cloud_account_id, row.cloud_region) != (account_id, wanted):
            raise problem(
                "cloud-invalid",
                detail=f"This environment already runs in {row.cloud_region}. Take it down there first, or use another environment.",
            )
        await session.execute(
            text("UPDATE environments SET cloud_account_id = :account, cloud_region = :region WHERE id = :id"),
            {"id": environment_id, "account": account_id, "region": wanted},
        )

    async def where(self, session: AsyncSession, *, environment_id: uuid.UUID) -> dict[str, Any] | None:
        """The account and region of an environment, or None when it is in no cloud."""
        row = (
            await session.execute(
                text(
                    "SELECT a.id, a.name, a.account, a.state_bucket, coalesce(e.cloud_region, a.region) AS region "
                    "FROM environments e JOIN cloud_accounts a ON a.id = e.cloud_account_id WHERE e.id = :id"
                ),
                {"id": environment_id},
            )
        ).first()
        return dict(row._mapping) if row is not None else None

    # ── signing in ─────────────────────────────────────────────────────────────

    async def __call__(
        self, session: AsyncSession, *, project_id: uuid.UUID, environment_name: str, account_ref: str
    ) -> dict[str, Any] | None:
        """The login of the account a command is about: the one it names, or the one its environment is in.

        It has to belong to the project's own organisation, whatever a route has checked before."""
        row = (
            await session.execute(
                text(
                    "SELECT a.*, e.cloud_region FROM cloud_accounts a "
                    "JOIN projects p ON p.id = :project AND p.tenant_id IS NOT DISTINCT FROM a.tenant_id "
                    "LEFT JOIN environments e ON e.cloud_account_id = a.id AND e.project_id = p.id AND e.name = :environment "
                    "WHERE CASE WHEN :ref <> '' THEN a.id::text = :ref ELSE e.id IS NOT NULL END LIMIT 1"
                ),
                {"project": project_id, "environment": environment_name, "ref": account_ref},
            )
        ).first()
        if row is None:
            return None
        login: dict[str, Any] = {
            "profile": row.profile or "",
            "role_arn": row.role_arn or "",
            "external_id": row.external_id or "",
            "region": row.cloud_region or row.region or "",
            "account": row.account,
            "state_bucket": row.state_bucket or "",
            "state_region": row.state_region or "",
        }
        if row.kind == "key":
            login |= {"access_key_id": row.access_key_id, **self._open(row.sealed, account_id=row.id)}
        return login
