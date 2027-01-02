# SPDX-License-Identifier: Apache-2.0
"""A provider whose network answers are scripted, behind the real adapter and router, and helpers to index a project.

Per §0.4.1 only a transport is substituted. `Provider.answers` holds what the provider replies, in order; every
request body it received is kept in `Provider.prompts`.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import httpx
from httpx import AsyncClient
from sqlalchemy import text
from src.ai.generation_port import RoutedArtifactModel
from src.ai.routing.endpoints import EndpointRegistry
from src.ai.routing.router import ModelRouter
from src.ai.routing.tiers import EndpointDescriptor, EndpointProtocol, ModelTier, TierChain, TierConfig
from src.auth.devices import DeviceService
from src.integrations.github_link import derive_link_key, seal_token

SERVER = "const app = require('express')()\napp.get('/healthz', (q, r) => r.send('ok'))\napp.listen(process.env.PORT || 4100)\n"
FILES = {
    "package.json": '{\n  "name": "shop",\n  "scripts": { "start": "node server.js" },\n  "dependencies": { "express": "^4.21.0" }\n}\n',
    "package-lock.json": '{ "lockfileVersion": 3 }\n',
    "server.js": SERVER,
}


class _NoCache:
    async def lookup(self, **_: object) -> None:
        return None

    async def store(self, **_: object) -> None:
        return None


class _Key:
    def get_secret_value(self) -> str:
        return "test-credential"


class _Keys:
    def resolve(self, _ref: str) -> _Key:
        return _Key()


class Provider:
    """The other side of the network."""

    def __init__(self) -> None:
        self.answers: list[str | httpx.Response] = []
        self.prompts: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.prompts.append(body["contents"][-1]["parts"][0]["text"])
        answer = self.answers.pop(0)
        if isinstance(answer, httpx.Response):
            return answer
        parts: list[dict[str, Any]] = [{"text": "Checking the port", "thought": True}, {"text": answer}]
        frame = {
            "candidates": [{"content": {"parts": parts}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20, "totalTokenCount": 120},
        }
        if "streamGenerateContent" in str(request.url):
            return httpx.Response(
                200, text=f"data: {json.dumps(frame)}\n\n", headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(200, json=frame)


def install_provider(app: Any) -> Provider:
    """Point every hosted default at one scripted provider, through the real router."""
    provider = Provider()
    app.state.error_lookup = None  # it asks GitHub, and a test does not
    names = [n.strip() for n in app.state.settings.generation_default_endpoints.split(",")]
    endpoints = {
        name: EndpointDescriptor(
            id=name,
            provider="google",
            model=name,
            protocol=EndpointProtocol.GOOGLE_NATIVE,
            base_url="https://provider.test",
            key_ref="google",
        )
        for name in names
    }
    config = TierConfig(tiers={ModelTier.SELF_HOSTED: TierChain(primary=names[0])}, endpoints=endpoints)
    keys = _Keys()
    registry = EndpointRegistry.from_config(
        config, http=httpx.AsyncClient(transport=httpx.MockTransport(provider)), key_resolver=keys
    )
    router = ModelRouter(tier_config=config, registry=registry, cache=_NoCache(), breakers={}, key_resolver=keys)  # type: ignore[arg-type]
    app.state.artifact_model = RoutedArtifactModel(router=router, tier=ModelTier.SELF_HOSTED, model=names[0])
    return provider


async def ensure_user(app: Any, *, user_id: Any, email: str, subject: str) -> None:
    """The signed-in user's row, which a real session always has."""
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO users (id, email, name, role, idp_subject, is_active) "
                "VALUES (:id, :email, 'Tester', 'admin', :subject, true) ON CONFLICT DO NOTHING"
            ),
            {"id": user_id, "email": email, "subject": subject},
        )
        await session.commit()


async def pair_agent(app: Any, project_id: str) -> None:
    """A paired agent whose policy bundle is the project's active one, which is what governance admits."""
    digest = "sha256:" + hashlib.sha256(project_id.encode()).hexdigest()
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO agent_devices (id, project_id, status, agent_version, platform, policy_bundle_digest, last_seq, last_seen) "
                "VALUES (gen_random_uuid(), :p, 'active', '0.0.1', 'linux', :d, 0, now())"
            ),
            {"p": project_id, "d": digest},
        )
        device = (
            await session.execute(text("SELECT id FROM agent_devices WHERE project_id = :p"), {"p": project_id})
        ).scalar_one()
        pepper = app.state.settings.envelope_pepper.get_secret_value()
        await DeviceService(pepper=pepper).provision_envelope_key(session, device)
        await session.execute(text("UPDATE policy_bundles SET active = false WHERE project_id = :p"), {"p": project_id})
        await session.execute(
            text(
                "INSERT INTO policy_bundles (id, digest, bundle, project_id, active) VALUES (gen_random_uuid(), :d, :b, :p, true)"
            ),
            {"p": project_id, "d": digest, "b": b"bundle"},
        )
        await session.commit()


async def link_github(app: Any, *, user_id: Any, tenant_id: Any, login: str, token: str) -> None:
    """A connected GitHub account, stored sealed as the real connection stores it."""
    key = derive_link_key(app.state.settings.envelope_pepper.get_secret_value())
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO github_account_links (user_id, tenant_id, github_login, github_user_id, access_token_sealed) "
                "VALUES (:u, :n, :l, 1, :t) ON CONFLICT (user_id) DO UPDATE SET github_login = excluded.github_login, "
                # Another test may have left its own account, and GitHub would not accept that token here.
                "access_token_sealed = excluded.access_token_sealed"
            ),
            {"u": user_id, "n": tenant_id, "l": login, "t": seal_token(token, user_id=user_id, key=key)},
        )
        await session.commit()


async def index_project(client: AsyncClient, project_id: str, files: dict[str, str] | None = None) -> None:
    """Submit the scan report an agent would, through the real route."""
    rows = [
        {
            "path": path,
            "content_hash": hashlib.sha256(body.encode()).hexdigest(),
            "size_bytes": len(body),
            "last_modified": "2026-12-22T00:00:00Z",
            "language": "javascript" if path.endswith(".js") else "json",
            "content": body,
            "chunks": [
                {
                    "chunk_index": 0,
                    "kind": "file",
                    "start_line": 1,
                    "end_line": body.count("\n") + 1,
                    "token_count": 5,
                    "text": body,
                }
            ],
        }
        for path, body in (files or FILES).items()
    ]
    report = {
        "schema_version": 1,
        "files": rows,
        "inventory": {"languages": ["javascript"], "file_count": len(rows), "entry_points": ["server.js"]},
    }
    response = await client.post(f"/api/v1/analysis/codebase/{project_id}/index", json=report)
    assert response.status_code < 300, response.text


def frames(body: str) -> list[tuple[str, dict[str, Any]]]:
    """The SSE events of a finished stream, in order."""
    found = []
    for block in body.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if "event" in lines:
            found.append((lines["event"], json.loads(lines["data"])))
    return found
