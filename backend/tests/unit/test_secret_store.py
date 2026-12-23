# SPDX-License-Identifier: Apache-2.0
"""Both secret stores. Infisical is played by a transport that keeps to its documented API."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from src.core.errors import ProblemException
from src.secrets.models import Secret
from src.secrets.store import InfisicalStore, LocalSealedStore, sealing_key


class FakeInfisical:
    """Folders, secrets and a login, with the status codes the real one answers with."""

    def __init__(self) -> None:
        self.kept: dict[tuple[str, str, str], str] = {}
        self.folders: set[tuple[str, str]] = set()
        self.tokens = 0
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        body: dict[str, Any] = json.loads(request.content or b"{}") or dict(request.url.params)
        if request.url.path.endswith("/universal-auth/login"):
            if body != {"clientId": "id", "clientSecret": "right"}:
                return httpx.Response(401, json={"message": "Invalid credentials"})
            self.tokens += 1
            return httpx.Response(200, json={"accessToken": f"token-{self.tokens}", "expiresIn": 7200})
        if request.headers.get("authorization") != "Bear" + f"er token-{self.tokens}":
            return httpx.Response(401, json={"message": "Token revoked"})
        if body["workspaceId"] != "infisical-project":
            return httpx.Response(404, json={"message": "Project not found"})
        if request.url.path == "/api/v1/folders":
            self.folders.add((body["environment"], f"/{body['name']}"))
            return httpx.Response(200, json={"folder": {}})
        if (body["environment"], body["secretPath"]) not in self.folders:
            return httpx.Response(404, json={"message": "Folder not found"})
        place = (body["environment"], body["secretPath"], request.url.path.rsplit("/", 1)[-1])
        if request.method == "POST":
            if place in self.kept:
                return httpx.Response(400, json={"message": "Secret already exist"})
        elif place not in self.kept:
            return httpx.Response(404, json={"message": "Secret not found"})
        if request.method != "GET":
            self.kept[place] = body["secretValue"]
        return httpx.Response(200, json={"secret": {"secretKey": place[2], "secretValue": self.kept[place]}})


def _store(fake: FakeInfisical, *, credential: str = "right", project: str = "infisical-project") -> InfisicalStore:
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return InfisicalStore(
        http, base_url="http://vault.test/", client_id="id", credential=credential, project_id=project
    )


def _secret() -> Secret:
    return Secret(project_id=uuid.uuid4(), environment="prod", key="DATABASE_URL")


async def test_infisical_keeps_and_returns_a_value() -> None:
    fake, secret = FakeInfisical(), _secret()
    await _store(fake).set_value(secret, "one")
    await _store(fake).set_value(secret, "two")
    assert secret.infisical_path == f"/forgeops-{secret.project_id}" and secret.encrypted_value is None
    assert await _store(fake).get_value(secret) == "two", "read by another process, so not from a memory of this one"


async def test_a_token_that_was_revoked_is_replaced() -> None:
    fake, secret = FakeInfisical(), _secret()
    store = _store(fake)
    await store.set_value(secret, "one")
    fake.tokens += 1
    assert await store.get_value(secret) == "one"


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"credential": "wrong"}, "refused to sign in to Infisical (401: Invalid credentials)"),
        ({"project": "somewhere-else"}, "refused to store DATABASE_URL (404: Project not found)"),
        ({"project": ""}, "INFISICAL_PROJECT_ID is not set"),
    ],
)
async def test_a_value_that_was_not_stored_is_never_reported_as_stored(change: dict[str, str], said: str) -> None:
    with pytest.raises(ProblemException) as refused:
        await _store(FakeInfisical(), **change).set_value(_secret(), "one")
    assert said in str(refused.value.problem.detail)


async def test_an_unreachable_infisical_is_named() -> None:
    fake = FakeInfisical()
    fake.down = True
    with pytest.raises(ProblemException) as refused:
        await _store(fake).get_value(_secret())
    assert "Infisical at http://vault.test could not be reached (ConnectError)" in str(refused.value.problem.detail)


async def test_a_sealed_value_opens_with_its_own_key_only() -> None:
    secret = _secret()
    await LocalSealedStore(sealing_key("change-me-locally")).set_value(secret, "one")
    assert b"one" not in (secret.encrypted_value or b"")
    assert await LocalSealedStore(sealing_key("change-me-locally")).get_value(secret) == "one"
    with pytest.raises(ProblemException) as refused:
        await LocalSealedStore(sealing_key("another-key")).get_value(secret)
    assert "LOCAL_SECRET_SEAL_KEY changed" in str(refused.value.problem.detail)


def test_a_key_of_32_bytes_is_used_as_it_is() -> None:
    exact = "k" * 32
    assert sealing_key(exact) == exact.encode() and len(sealing_key("short")) == 32
    with pytest.raises(ValueError, match="empty"):
        sealing_key("")
