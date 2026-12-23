# SPDX-License-Identifier: Apache-2.0
"""Where secret values are kept: sealed in ForgeOps' own database, or in the user's Infisical project."""

from __future__ import annotations

import os
import time
from typing import Any, Final, Protocol

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..core.errors import problem
from .models import Secret

_KEY_BYTES: Final = 32
_NONCE_BYTES: Final = 12
_LABEL: Final = b"forgeops-project-secret-v1"


class SecretStore(Protocol):
    """Reads and writes values. A value that could not be stored or read is an error, never a silent success."""

    async def get_value(self, secret: Secret) -> str: ...

    async def set_value(self, secret: Secret, value: str) -> None: ...


def sealing_key(configured: str) -> bytes:
    """The AES-256 key for whatever `LOCAL_SECRET_SEAL_KEY` holds. A value of exactly 32 bytes is the key itself."""
    raw = configured.encode("utf-8")
    if not raw:
        raise ValueError("LOCAL_SECRET_SEAL_KEY is empty, so secrets cannot be sealed")
    if len(raw) == _KEY_BYTES:
        return raw
    return HKDF(algorithm=hashes.SHA256(), length=_KEY_BYTES, salt=_LABEL, info=_LABEL).derive(raw)


class LocalSealedStore:
    """AES-256-GCM in the `secrets` table, under a key that is only in the environment."""

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != _KEY_BYTES:
            raise ValueError("Master key must be exactly 32 bytes for AES-256-GCM")
        self._aesgcm = AESGCM(master_key)

    async def get_value(self, secret: Secret) -> str:
        sealed = secret.encrypted_value
        if not sealed:
            raise problem(
                "secret-store-unavailable",
                detail=f"{secret.key} was stored in another secret store than the one this installation uses now. Save its value again.",
            )
        try:
            return self._aesgcm.decrypt(sealed[:_NONCE_BYTES], sealed[_NONCE_BYTES:], None).decode("utf-8")
        except InvalidTag:
            raise problem(
                "secret-store-unavailable",
                detail=f"{secret.key} cannot be opened, because LOCAL_SECRET_SEAL_KEY changed after it was stored. Save its value again.",
            ) from None

    async def set_value(self, secret: Secret, value: str) -> None:
        nonce = os.urandom(_NONCE_BYTES)
        secret.encrypted_value = nonce + self._aesgcm.encrypt(nonce, value.encode("utf-8"), None)
        secret.infisical_path = None


class InfisicalStore:
    """Values in one Infisical project, in a folder for each ForgeOps project. The row here holds only the folder."""

    def __init__(
        self, http: httpx.AsyncClient, *, base_url: str, client_id: str, credential: str, project_id: str
    ) -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")
        self._login = {"clientId": client_id, "clientSecret": credential}
        self._project_id = project_id
        self._token = ""
        self._token_until = 0.0

    async def get_value(self, secret: Secret) -> str:
        answer = await self._call("GET", f"/api/v3/secrets/raw/{secret.key}", self._place(secret))
        if answer.status_code == 404:
            raise problem(
                "secret-store-unavailable", detail=f"{secret.key} is not in Infisical any more. Save its value again."
            )
        self._expect(answer, f"read {secret.key}")
        return str(answer.json()["secret"]["secretValue"])

    async def set_value(self, secret: Secret, value: str) -> None:
        if not secret.infisical_path:
            folder = f"forgeops-{secret.project_id}"
            secret.infisical_path = f"/{folder}"
            # An answer other than success usually means that the folder is there already. If it is not, storing the
            # value says so.
            await self._call(
                "POST",
                "/api/v1/folders",
                {
                    "workspaceId": self._project_id,
                    "environment": secret.environment,
                    "name": folder,
                    "path": "/",
                },
            )
        body = {**self._place(secret), "secretValue": value, "type": "shared"}
        answer = await self._call("PATCH", f"/api/v3/secrets/raw/{secret.key}", body)
        if answer.status_code == 404:
            answer = await self._call("POST", f"/api/v3/secrets/raw/{secret.key}", body)
        self._expect(answer, f"store {secret.key}")
        secret.encrypted_value = None

    def _place(self, secret: Secret) -> dict[str, str]:
        return {
            "workspaceId": self._project_id,
            "environment": secret.environment,
            "secretPath": secret.infisical_path or "/",
        }

    async def _call(self, method: str, path: str, arguments: dict[str, Any]) -> httpx.Response:
        if not self._login["clientId"] or not self._project_id:
            raise problem(
                "secret-store-unavailable",
                detail="Infisical is chosen for secrets, but INFISICAL_CLIENT_ID or INFISICAL_PROJECT_ID is not set.",
            )
        for attempt in (1, 2):
            if time.monotonic() >= self._token_until:
                login = await self._send("POST", "/api/v1/auth/universal-auth/login", json=self._login)
                self._expect(login, "sign in to Infisical")
                granted = login.json()
                self._token = str(granted["accessToken"])
                self._token_until = time.monotonic() + max(float(granted.get("expiresIn") or 600) - 30, 30)
            where = {"params": arguments} if method == "GET" else {"json": arguments}
            answer = await self._send(method, path, headers={"Authorization": "Bear" + f"er {self._token}"}, **where)
            if answer.status_code != 401 or attempt == 2:
                return answer
            self._token_until = 0.0  # revoked before its time
        raise AssertionError("unreachable")

    async def _send(self, method: str, path: str, **request: Any) -> httpx.Response:
        try:
            return await self._http.request(method, f"{self._base_url}{path}", **request)
        except httpx.HTTPError as exc:
            raise problem(
                "secret-store-unavailable",
                detail=f"Infisical at {self._base_url} could not be reached ({type(exc).__name__}).",
            ) from exc

    def _expect(self, answer: httpx.Response, doing: str) -> None:
        if answer.is_success:
            return
        try:
            said = str(answer.json().get("message") or "")
        except ValueError:
            said = ""
        raise problem(
            "secret-store-unavailable",
            detail=f"Infisical refused to {doing} ({answer.status_code}{f': {said[:300]}' if said else ''}).",
        )
