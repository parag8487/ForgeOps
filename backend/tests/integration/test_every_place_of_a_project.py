# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""One environment of a project can be on this computer, on Vercel and on Cloudflare Pages at once.

Two of them may even have been made from the same Dockerfile. Each is listed by itself, is taken down by itself, and keeps
its record for as long as it is there.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import text

from .aws_support import Computer
from .test_cloud_accounts import computer, environment  # noqa: F401 - the computer with the agent on it
from .test_plan_runs import provider, readiness_app  # noqa: F401 - the app with real policies and an agent

PLACES = {"docker": "Dockerfile", "cloudflare": "Dockerfile", "vercel": "portfolio"}


async def _put(app: Any, project_id: str, where: str, kind: str, **delivery: Any) -> str:
    row = str(uuid.uuid4())
    report = {"workloads": [{"kind": "container", "name": "shop-web"}]} if kind == "docker" else {}
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO deployments (id, project_id, environment_id, status, healthy, stable, manifests, manifest_digest, "
                "delivery, report, completed_at) VALUES (:id, :p, :e, 'applied', true, true, CAST(:m AS jsonb), :digest, "
                "CAST(:d AS jsonb), CAST(:r AS jsonb), clock_timestamp())"
            ),
            {
                "id": row,
                "p": project_id,
                "e": where,
                "m": json.dumps([PLACES[kind]]),
                "digest": "sha256:" + "0" * 64,
                "d": json.dumps({"kind": kind, "title": kind, **delivery}),
                "r": json.dumps(report),
            },
        )
        await session.commit()
    return row


async def _running(client: AsyncClient, project_id: str) -> set[str]:
    places = (await client.get("/api/v1/deployments")).json()["places"]
    return {one["running"]["kind"] for one in places if one["project_id"] == project_id and one["running"]}


async def test_nothing_that_still_runs_loses_its_record(
    client: AsyncClient, project_id: str, readiness_app: Any
) -> None:
    where = await environment(client, project_id, "development")
    for kind in PLACES:
        await _put(readiness_app, project_id, where, kind)
    assert await _running(client, project_id) == set(PLACES)
    at = f"/api/v1/projects/{project_id}/environments/{where}"

    refused = await client.delete(at)
    assert refused.status_code == 422, refused.text
    said = refused.json()["detail"]
    assert "Cloudflare Pages" in said and "Vercel" in said and "this computer" in said

    # Taking the container down says nothing about the website that was made from the same file.
    await _put(readiness_app, project_id, where, "docker", destroy=True)
    assert await _running(client, project_id) == {"cloudflare", "vercel"}
    said = (await client.delete(at)).json()["detail"]
    assert "Cloudflare Pages and Vercel" in said and "this computer" not in said

    await _put(readiness_app, project_id, where, "vercel", destroy=True)
    left = await _put(readiness_app, project_id, where, "cloudflare")
    # Somebody may decide that it stays online without ForgeOps.
    assert (await client.post(f"/api/v1/projects/{project_id}/deployments/{left}/forget")).status_code == 204
    assert (await client.delete(at)).status_code == 200


async def test_a_container_keeps_its_project_from_being_deleted(
    client: AsyncClient, project_id: str, readiness_app: Any
) -> None:
    where = await environment(client, project_id, "development")
    await _put(readiness_app, project_id, where, "docker")
    name = (await client.get(f"/api/v1/projects/{project_id}")).json()["name"]
    body = {"confirm_name": name, "reason": "x"}
    kept = await client.request("DELETE", f"/api/v1/projects/{project_id}", json=body)
    assert kept.status_code == 422 and "still runs on this computer" in kept.json()["detail"], kept.text
    await _put(readiness_app, project_id, where, "docker", destroy=True)
    gone = await client.request("DELETE", f"/api/v1/projects/{project_id}", json=body)
    assert gone.status_code == 200, gone.text


async def test_a_project_shows_its_own_containers_only(
    computer: Computer, client: AsyncClient, project_id: str, readiness_app: Any
) -> None:
    where = await environment(client, project_id, "development")
    row = await _put(readiness_app, project_id, where, "docker")
    computer.says["docker.inventory"] = {
        "containers": [
            {"name": "shop-web", "image": "forgeops/shop-web:1", "state": "running"},
            {
                "name": "forgeops-backend-1",
                "image": "forgeops-backend",
                "compose_project": "forgeops",
                "state": "running",
            },
            {"name": "shop-web-2", "image": "nginx", "state": "running"},
        ],
        "images": [{"repository": "forgeops/shop-web", "tag": "1"}, {"repository": "nginx", "tag": "latest"}],
        "volumes": [{"name": "shop-web-data"}, {"name": "forgeops_postgres"}],
        "networks": [{"name": "bridge"}],
        "stats_sampled": False,
    }
    at = f"/api/v1/projects/{project_id}/docker/inventory"
    own = (await client.get(f"{at}?stats=false&own=true")).json()
    assert [one["name"] for one in own["containers"]] == ["shop-web"]
    assert own["containers"][0]["deployment"] == {"id": row, "environment": "development"}
    assert [one["repository"] for one in own["images"]] == ["forgeops/shop-web"]
    assert [one["name"] for one in own["volumes"]] == ["shop-web-data"] and own["networks"] == []
    assert len((await client.get(f"{at}?stats=false")).json()["containers"]) == 3
