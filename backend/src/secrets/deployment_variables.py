# SPDX-License-Identifier: Apache-2.0
"""What a deployment runs with: the variables of its environment, and the vault's secrets for the same environment.

Implements `governance.chokepoint.DeploymentVariables`. It lives here because only this domain may open a secret.
"""

from __future__ import annotations

import uuid
from typing import Final, Protocol

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .injection import inject_secrets
from .models import SECRET_ENVIRONMENTS, Secret
from .store import SecretStore

#: How the vault names each kind of environment. A custom one is matched by its own name.
_VAULT_NAMES: Final = {"development": "dev", "test": "test", "staging": "staging", "production": "prod"}
#: What ForgeOps itself uses, such as the registry login, is not the application's.
_OWN_PREFIX: Final = "FORGEOPS_"


class EnvironmentVariables(Protocol):
    async def resolved_variables(self, session: AsyncSession, *, environment_id: uuid.UUID) -> dict[str, str]: ...


class StoredVariables:
    def __init__(self, *, store: SecretStore, environments: EnvironmentVariables) -> None:
        self._store = store
        self._environments = environments

    async def __call__(self, session: AsyncSession, *, project_id: uuid.UUID, environment_name: str) -> dict[str, str]:
        row = (
            await session.execute(
                text("SELECT id, kind, name FROM environments WHERE project_id = :p AND name = :n"),
                {"p": project_id, "n": environment_name},
            )
        ).one_or_none()
        if row is None:
            return {}
        name = _VAULT_NAMES.get(str(row.kind), str(row.name).lower())
        kept: list[Secret] = []
        if name in SECRET_ENVIRONMENTS:
            found = await session.execute(
                select(Secret).where(Secret.project_id == project_id, Secret.environment == name).order_by(Secret.key)  # type: ignore[arg-type]
            )
            kept = [secret for secret in found.scalars() if not secret.key.startswith(_OWN_PREFIX)]
        # The environment's own variable is the more specific of two with one name.
        return {
            **await inject_secrets(kept, self._store),
            **await self._environments.resolved_variables(session, environment_id=row.id),
        }
