# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: F811 - pytest finds a fixture by its name, which is also how a test asks for it
"""Connecting an AWS account: whose it is, what is kept of a login, and where an environment runs in it."""

from __future__ import annotations

import uuid
from typing import Any

import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import text
from src.auth.dependencies import require_principal
from src.auth.principal import Principal, UserRole

from tests import synthetic_secrets

from .aws_support import ACCOUNT, SEEN, Computer
from .engineer_support import ensure_user, pair_agent
from .readiness_app_support import USER
from .test_plan_runs import readiness_app  # noqa: F401 - the app with real policies and an agent
from .wiring import wires

KEY = {
    "kind": "key",
    "access_key_id": synthetic_secrets.aws_access_key_id(),
    "secret_access_key": "wJalr-a-secret-of-aws-EXAMPLE",
}


@pytest_asyncio.fixture
async def computer(readiness_app: Any, project_id: str) -> Computer:
    await ensure_user(readiness_app, user_id=USER, email="scorer@example.invalid", subject="readiness-test")
    async with readiness_app.state.sessionmaker() as session:
        await session.execute(text("DELETE FROM cloud_accounts"))  # the organisation is the same one in every test
        await session.commit()
        paired = await session.execute(text("SELECT 1 FROM agent_devices WHERE project_id = :p"), {"p": project_id})
        if paired.first() is None:
            await pair_agent(readiness_app, project_id)
    played = Computer(readiness_app)
    readiness_app.state.governance_chokepoint._sink = played  # noqa: SLF001 - the transport, and nothing behind it
    return played


async def connect(client: AsyncClient, project_id: str, **login: Any) -> dict[str, Any]:
    answer = await client.post(f"/api/v1/projects/{project_id}/cloud/accounts", json=login)
    assert answer.status_code == 201, answer.text
    return dict(answer.json())


async def environment(client: AsyncClient, project_id: str, name: str = "staging", **more: Any) -> str:
    made = await client.post(
        f"/api/v1/projects/{project_id}/environments", json={"name": name, "kind": "staging", **more}
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _everything_written(app: Any) -> str:
    """Every row a login could have leaked into."""
    async with app.state.sessionmaker() as session:
        rows = await session.execute(
            text(
                "SELECT string_agg(row, '') FROM (SELECT t::text AS row FROM cloud_accounts t UNION ALL SELECT t::text FROM "
                "change_sets t UNION ALL SELECT t::text FROM audit_events t UNION ALL SELECT t::text FROM deployments t) all_of_it"
            )
        )
        return str(rows.scalar_one())


async def test_the_computer_is_asked_what_it_has(client: AsyncClient, project_id: str, computer: Computer) -> None:
    computer.says["infrastructure.tools"] = {
        "logins": {"cli": "2.40.0", "can_sign_in": True, "profiles": [{"name": "work", "kind": "sso"}]},
        "tool": "",
        "good": False,
        "can_install": "1.12.5",
    }
    has = (await client.get(f"/api/v1/projects/{project_id}/cloud/computer")).json()
    assert has["logins"]["profiles"] == [{"name": "work", "kind": "sso"}] and has["can_install"] == "1.12.5"

    installing = await client.post(f"/api/v1/projects/{project_id}/cloud/computer/opentofu")
    action = f"/api/v1/projects/{project_id}/cloud/actions/{installing.json()['change_set_id']}"
    assert (await client.get(action)).json()["ended"] is False
    await computer.answers("installed", {"version": "1.12.5"})
    assert (await client.get(action)).json() == {
        "status": "applied",
        "operation": "tools.install",
        "ended": True,
        "worked": True,
        "result": {"status": "installed", "version": "1.12.5"},
    }


@wires("cloud_accounts")
async def test_an_account_is_connected_in_the_region_its_login_names(
    client: AsyncClient, project_id: str, computer: Computer
) -> None:
    made = await connect(client, project_id, kind="profile", profile="work")
    [asked] = computer.sent("aws.look")
    assert asked["aws"] == {
        "profile": "work",
        "role_arn": "",
        "external_id": "",
        "region": "",  # nobody chose one, so the login decides
        "account": "",
        "state_bucket": "",
        "state_region": "",
    }
    assert (made["account"], made["region"], made["who"]) == (ACCOUNT, "eu-central-1", "the user sam")
    assert made["name"] == f"AWS {ACCOUNT}" and made["resources"] == SEEN["resources"] and made["state_bucket"] is None

    listed = (await client.get("/api/v1/cloud/accounts")).json()["accounts"]
    assert [one["id"] for one in listed] == [made["id"]]
    assert "resources" not in listed[0] and listed[0]["resource_count"] == 1

    # From now on the login is only good for this account.
    await client.post(f"/api/v1/projects/{project_id}/cloud/accounts/{made['id']}/look")
    assert computer.sent("aws.look")[-1]["aws"]["account"] == ACCOUNT


async def test_a_region_is_asked_for_when_the_login_names_none(
    client: AsyncClient, project_id: str, computer: Computer
) -> None:
    computer.says["aws.look"] = SEEN | {"region": "us-east-1", "region_from": "nowhere", "suggested": "ap-south-1"}
    made = await connect(client, project_id, kind="browser")
    assert made["region"] is None and made["suggested_region"] == "ap-south-1"
    prepare = f"/api/v1/projects/{project_id}/cloud/accounts/{made['id']}/prepare"
    refused = await client.post(prepare, json={})
    assert refused.status_code == 422 and "Choose the region first" in refused.json()["detail"]

    account = f"/api/v1/cloud/accounts/{made['id']}"
    assert (await client.patch(account, json={"region": "--profile"})).status_code == 422
    changed = await client.patch(account, json={"region": "sa-east-1", "name": "The shop"})
    assert (changed.json()["region"], changed.json()["name"]) == ("sa-east-1", "The shop")

    started = await client.post(prepare, json={"show_everything": True})
    assert started.status_code == 202 and started.json()["status"] == "applying"
    [asked] = computer.sent("aws.prepare")
    assert asked["show_everything"] is True and asked["aws"]["region"] == "sa-east-1"
    bucket = f"forgeops-state-{ACCOUNT}-sa-east-1"
    await computer.answers("prepared", {"account": ACCOUNT, "state_bucket": bucket, "state_region": "sa-east-1"})
    assert (await client.get(account)).json()["state_bucket"] == bucket

    # Somebody deletes it. The next look finds that out, and another one can be made in its place.
    look = f"/api/v1/projects/{project_id}/cloud/accounts/{made['id']}/look"
    computer.says["aws.look"] = SEEN | {"state_bucket": bucket, "state_ready": False}
    assert (await client.post(look)).json()["state_gone"] is True
    await client.post(prepare, json={})
    another = f"forgeops-state-{ACCOUNT}-eu-west-1"
    await computer.answers("prepared", {"account": ACCOUNT, "state_bucket": another, "state_region": "eu-west-1"})
    now = (await client.get(account)).json()
    assert (now["state_bucket"], now["state_region"], now["state_gone"]) == (another, "eu-west-1", False)


async def test_a_key_is_sealed_and_only_joins_a_command(
    client: AsyncClient, project_id: str, computer: Computer, readiness_app: Any
) -> None:
    made = await connect(client, project_id, **KEY, region="eu-west-1")
    [asked] = computer.sent("aws.look")
    assert asked["aws"]["access_key_id"] == KEY["access_key_id"]
    assert asked["aws"]["secret_access_key"] == KEY["secret_access_key"] and asked["aws"]["region"] == "eu-west-1"
    assert made["access_key_hint"] == "…MPLE"
    everywhere = await _everything_written(readiness_app) + str(made)
    assert KEY["secret_access_key"] not in everywhere
    assert KEY["secret_access_key"].encode().hex() not in everywhere


async def test_a_login_that_aws_refuses_is_not_kept(
    client: AsyncClient, project_id: str, computer: Computer, readiness_app: Any
) -> None:
    computer.says["aws.look"] = "AWS does not know this access key."
    refused = await client.post(f"/api/v1/projects/{project_id}/cloud/accounts", json=KEY)
    assert refused.status_code == 422 and refused.json()["detail"] == "AWS does not know this access key."
    assert (await client.get("/api/v1/cloud/accounts")).json() == {"accounts": []}
    async with readiness_app.state.sessionmaker() as session:
        assert (await session.execute(text("SELECT count(*) FROM cloud_accounts"))).scalar_one() == 0
    half = {k: v for k, v in KEY.items() if k != "secret_access_key"}
    assert (await client.post(f"/api/v1/projects/{project_id}/cloud/accounts", json=half)).status_code == 422


async def test_a_login_that_stops_working_says_so_and_is_kept(
    client: AsyncClient, project_id: str, computer: Computer
) -> None:
    made = await connect(client, project_id, kind="profile", profile="work")
    computer.says["aws.look"] = "Your AWS sign-in on this computer has expired."
    look = f"/api/v1/projects/{project_id}/cloud/accounts/{made['id']}/look"
    assert (await client.post(look)).status_code == 422
    [kept] = (await client.get("/api/v1/cloud/accounts")).json()["accounts"]
    assert kept["problem"] == "Your AWS sign-in on this computer has expired." and kept["account"] == ACCOUNT
    computer.says["aws.look"] = SEEN
    assert (await client.post(look)).json()["problem"] is None
    computer.says["aws.look"] = SEEN | {"account": "999999999999"}
    another = await client.post(look)
    assert another.status_code == 422 and "Connect the other one separately" in another.json()["detail"]


async def test_connecting_the_same_account_again_only_changes_how_to_sign_in(
    client: AsyncClient, project_id: str, computer: Computer
) -> None:
    computer.says["aws.look"] = SEEN | {"state_ready": True}
    first = await connect(client, project_id, kind="profile", profile="work")
    assert first["state_bucket"] == SEEN["state_bucket"]
    await client.patch(f"/api/v1/cloud/accounts/{first['id']}", json={"name": "The shop"})
    staging = await environment(client, project_id)
    place = f"/api/v1/projects/{project_id}/cloud/places/{staging}"
    assert (await client.put(place, json={"account_id": first["id"], "region": "us-east-1"})).status_code == 200

    computer.says["aws.look"] = SEEN
    second = await connect(client, project_id, **KEY)
    [only] = (await client.get("/api/v1/cloud/accounts")).json()["accounts"]
    assert (only["id"], only["kind"], only["name"]) == (second["id"], "key", "The shop")
    assert only["state_bucket"] == first["state_bucket"] and only["used_by"] == ["indexed-subject / staging"]
    [its] = [
        e
        for e in (await client.get(f"/api/v1/projects/{project_id}/cloud/places")).json()["environments"]
        if e["id"] == staging
    ]
    assert (its["account_id"], its["region"], its["account_name"]) == (second["id"], "us-east-1", "The shop")


async def test_an_account_somebody_uses_is_not_forgotten_by_accident(
    client: AsyncClient, project_id: str, computer: Computer
) -> None:
    made = await connect(client, project_id, kind="profile", profile="work")
    staging = await environment(client, project_id)
    unknown = f"/api/v1/projects/{project_id}/cloud/places/{uuid.uuid4()}"
    assert (await client.put(unknown, json={"account_id": made["id"], "region": "us-east-1"})).status_code == 404
    await client.put(
        f"/api/v1/projects/{project_id}/cloud/places/{staging}", json={"account_id": made["id"], "region": "us-east-1"}
    )
    account = f"/api/v1/cloud/accounts/{made['id']}"
    refused = await client.delete(account)
    assert refused.status_code == 422 and "indexed-subject / staging run in this account" in refused.json()["detail"]
    assert (await client.delete(f"{account}?even_if_used=true")).status_code == 204
    assert (await client.get(account)).status_code == 404
    [its] = [
        e
        for e in (await client.get(f"/api/v1/projects/{project_id}/cloud/places")).json()["environments"]
        if e["id"] == staging
    ]
    assert its["account_id"] is None and its["region"] is None


async def test_an_environment_is_only_reached_through_its_own_project(client: AsyncClient, project_id: str) -> None:
    """Its variables could be read and changed through any project at all, by somebody who knew its id."""
    theirs = await environment(client, project_id, "staging")
    mine = (await client.post("/api/v1/projects", json={"name": "mine", "path": "/srv/mine", "settings": {}})).json()[
        "id"
    ]
    at = f"/api/v1/projects/{mine}/environments/{theirs}"
    value = {"key": "DATABASE_URL", "value": "postgres://elsewhere", "is_secret": False}
    for answer in (
        await client.get(f"{at}/variables"),
        await client.put(f"{at}/variables", json=value),
        await client.get(f"{at}/promotion"),
        await client.patch(at, json={"requires_approval": False}),
        await client.delete(at),
    ):
        assert answer.status_code == 404, answer.text
    own = f"/api/v1/projects/{project_id}/environments/{theirs}"
    assert (await client.get(f"{own}/variables")).json()["variables"] == []
    assert (await client.delete(own)).status_code == 200
    assert (await client.delete(f"/api/v1/projects/{mine}/environments/not-an-id")).status_code == 422


async def test_an_account_of_another_organisation_is_not_there(
    client: AsyncClient, project_id: str, computer: Computer, readiness_app: Any
) -> None:
    made = await connect(client, project_id, kind="profile", profile="work")
    stranger, their_organisation = uuid.uuid4(), uuid.uuid4()
    await ensure_user(readiness_app, user_id=stranger, email="else@example.invalid", subject="else")
    mine = readiness_app.dependency_overrides[require_principal]
    readiness_app.dependency_overrides[require_principal] = lambda: Principal.for_user(
        user_id=stranger,
        subject="else",
        email="else@example.invalid",
        role=UserRole.ADMIN,
        tenant_id=their_organisation,
    )
    theirs = (
        await client.post("/api/v1/projects", json={"name": "theirs", "path": "/srv/theirs", "settings": {}})
    ).json()["id"]
    staging, commands = await environment(client, theirs), len(computer.commands)
    account = f"/api/v1/cloud/accounts/{made['id']}"
    for answer in (
        await client.get(account),
        await client.patch(account, json={"name": "mine now"}),
        await client.delete(f"{account}?even_if_used=true"),
        await client.post(f"/api/v1/projects/{theirs}/cloud/accounts/{made['id']}/look"),
        await client.post(f"/api/v1/projects/{theirs}/cloud/accounts/{made['id']}/prepare", json={}),
        await client.put(
            f"/api/v1/projects/{theirs}/cloud/places/{staging}",
            json={"account_id": made["id"], "region": "us-east-1"},
        ),
    ):
        assert answer.status_code == 404, answer.text
    assert (await client.get("/api/v1/cloud/accounts")).json() == {"accounts": []}
    assert len(computer.commands) == commands, "nothing was asked with somebody else's login"
    async with readiness_app.state.sessionmaker() as session:
        # Not even if a route forgot to ask whose it is.
        assert (
            await readiness_app.state.cloud_accounts(
                session, project_id=uuid.UUID(theirs), environment_name="", account_ref=made["id"]
            )
            is None
        )
    readiness_app.dependency_overrides[require_principal] = mine
    assert (await client.get(account)).json()["name"] == f"AWS {ACCOUNT}"
