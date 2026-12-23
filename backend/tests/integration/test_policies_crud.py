# SPDX-License-Identifier: Apache-2.0
"""The Policies page: who may write a rule, what is checked before it is kept, and who sees it."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from src.auth.dependencies import require_principal
from src.auth.models import UserRole
from src.auth.principal import Principal
from src.governance.chokepoint import ALLOWED_APPROVAL_OPERATIONS, READ_OPERATIONS, REVERT_OPERATION
from src.policies.rules import RuleBook

from tests.integration.opa_server import GOVERNANCE_POLICY_DIR, opa_server
from tests.integration.production_app import apply_committed_baseline_env, real_app_lifespan
from tests.integration.wiring import wires

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]

TENANT = uuid.UUID("55555555-5555-5555-5555-555555555555")
OTHER_TENANT = uuid.UUID("66666666-6666-6666-6666-666666666666")
USER = uuid.UUID("44444444-4444-4444-4444-444444444444")

#: Names this module creates, so teardown removes exactly its own rows rather than emptying the
#: table. A `DELETE FROM policies` would pass and would also destroy anything another module left
#: behind, which is how a suite becomes order-dependent.
OWNED_NAMES = (
    "Quiet Fridays",
    "Listed Policy A",
    "Listed Policy B",
    "Other Tenant Policy",
)


def _principal(tenant_id: uuid.UUID = TENANT) -> Principal:
    return Principal.for_user(
        user_id=USER,
        subject="policies-test",
        email="policy-author@example.invalid",
        role=UserRole.ADMIN,
        tenant_id=tenant_id,
    )


@pytest_asyncio.fixture
async def policies_app(
    monkeypatch: pytest.MonkeyPatch,
    schema_at_head: str,
) -> AsyncIterator[Any]:
    from src.main import create_app

    with opa_server(GOVERNANCE_POLICY_DIR) as opa_url:
        apply_committed_baseline_env(monkeypatch)
        monkeypatch.setenv("APP_ENV", "test")
        monkeypatch.setenv("DATABASE_URL", schema_at_head)
        monkeypatch.setenv("OPA_URL", opa_url)

        app = create_app()
        app.dependency_overrides[require_principal] = _principal

        async with real_app_lifespan(app):
            yield app

    app.dependency_overrides.clear()

    engine = create_async_engine(schema_at_head)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM policies WHERE name = ANY(:names)"), {"names": list(OWNED_NAMES)})
            # An active bundle for everybody would be in the way of every test that publishes its own.
            await conn.execute(text("DELETE FROM policy_bundles WHERE project_id IS NULL"))
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def client(policies_app: Any) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=policies_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


def _rego(answer: str = "allow") -> str:
    return f'default decision := "{answer}"\n'


QUIET_FRIDAYS = """default decision := "allow"

decision := "deny" if {
	time.weekday(time.parse_rfc3339_ns(input.now_rfc3339)) == "Friday"
	input.operation == "iac.apply"
}
"""


async def _recorded(app: Any, resource: str) -> list[tuple[str, str]]:
    async with app.state.sessionmaker() as session:
        rows = await session.execute(
            text("SELECT action, reason FROM audit_events WHERE resource_id = :r ORDER BY seq"), {"r": resource}
        )
        return [(row.action, row.reason) for row in rows]


@wires("rule_book")
async def test_a_rule_is_kept_changed_and_removed_and_every_step_is_recorded(
    policies_app: Any, client: AsyncClient
) -> None:
    said = {"name": "Quiet Fridays", "description": "No infrastructure on a Friday.", "rego_rules": QUIET_FRIDAYS}
    created = await client.post("/api/v1/policies", json=said)
    assert created.status_code == 201, created.text
    rule = created.json()
    assert {key: rule[key] for key in said} == said and rule["enabled"] and rule["created_at"] and rule["updated_at"]
    at = f"/api/v1/policies/{rule['id']}"
    assert (await client.get(at)).json() == rule

    assert (await client.patch(at, json={"enabled": False})).json()["enabled"] is False
    changed = await client.patch(at, json={"description": "None at all.", "rego_rules": _rego("deny")})
    assert (changed.json()["description"], changed.json()["enabled"]) == ("None at all.", False)
    assert (await client.delete(at)).status_code == 204
    # A rule that is gone and one of somebody else answer the same, or the answer would tell which ids exist.
    assert (await client.get(at)).status_code == 403
    assert await _recorded(policies_app, rule["id"]) == [
        ("policy_created", "the rule 'Quiet Fridays'"),
        ("policy_updated", "the rule 'Quiet Fridays' switched off"),
        ("policy_updated", "the rule 'Quiet Fridays' changed: description, rego_rules"),
        ("policy_deleted", "the rule 'Quiet Fridays'"),
    ]


async def test_only_an_administrator_writes_rules(policies_app: Any, client: AsyncClient) -> None:
    rule = (await client.post("/api/v1/policies", json={"name": "Quiet Fridays", "rego_rules": _rego()})).json()
    policies_app.dependency_overrides[require_principal] = lambda: replace(_principal(), role=UserRole.DEVELOPER)
    at = f"/api/v1/policies/{rule['id']}"
    refused = [
        await client.post("/api/v1/policies", json={"name": "Listed Policy A", "rego_rules": _rego()}),
        await client.patch(at, json={"enabled": False}),
        await client.delete(at),
        await client.post("/api/v1/policies/publish"),
    ]
    assert [answer.status_code for answer in refused] == [403] * 4
    assert (await client.get(at)).json()["enabled"] is True, "reading is for everybody"


async def test_what_can_not_decide_is_not_kept(client: AsyncClient) -> None:
    async def refused(rego: str, **more: Any) -> str:
        answer = await client.post("/api/v1/policies", json={"name": "Quiet Fridays", "rego_rules": rego, **more})
        assert answer.status_code == 422 and answer.json()["type"].endswith("/policy-invalid"), answer.text
        return str(answer.json()["detail"])

    assert (await refused('default decision := "allow"\ndecision := "deny" if {')).startswith("Line 2: ")
    assert "It has no answer when" in await refused('decision := "deny" if input.environment == "x"')
    assert "It has no answer when" in await refused("")
    # One that was written before rules counted, and says nothing, cannot be switched on either.
    kept = {"name": "Quiet Fridays", "rego_rules": "", "parameters": {"blocked_weekdays": ["Friday"]}}
    values = await client.post("/api/v1/policies", json=kept)
    assert values.status_code == 201, "values for ForgeOps' own rules need no text"
    emptied = await client.patch(f"/api/v1/policies/{values.json()['id']}", json={"parameters": {}, "enabled": True})
    assert emptied.status_code == 422
    unknown = await client.post("/api/v1/policies", json={**kept, "parameters": {"blocked_days": ["Friday"]}})
    assert unknown.status_code == 422 and "blocked_days" in unknown.text


async def test_a_rule_is_tried_before_it_is_kept(client: AsyncClient) -> None:
    async def ask(rego: str) -> Any:
        examples = [
            {"operation": "iac.apply", "environment": "production", "now": "2026-12-25T10:00:00Z"},
            {"operation": "iac.apply", "environment": "production", "now": "2026-12-21T10:00:00+05:30"},
            {"operation": "changeset.apply", "files": [{"path": "Dockerfile", "action": "create"}]},
        ]
        return await client.post("/api/v1/policies/try", json={"rego_rules": rego, "examples": examples})

    tried = await ask(QUIET_FRIDAYS)
    assert tried.status_code == 200, tried.text
    assert [answer["decision"] for answer in tried.json()["answers"]] == ["deny", "allow", "allow"]
    silent = (await ask('decision := "deny" if input.environment == "production"')).json()["answers"]
    assert silent[2] == {"decision": None, "reason": ""}, "saying nothing is shown as such, and is no allow"
    broken = await ask("decision := ")
    assert broken.status_code == 422 and "Line 1" in broken.json()["detail"]


async def test_everything_a_rule_is_asked_about_has_words(client: AsyncClient) -> None:
    """Every change the chokepoint asks the rules about, and nothing that only looks."""
    told = {one["operation"]: one["what"] for one in (await client.get("/api/v1/policies/changes")).json()}
    asked_about = {REVERT_OPERATION, *ALLOWED_APPROVAL_OPERATIONS}
    assert set(told) == asked_about and not set(told) & READ_OPERATIONS and all(told.values())


async def test_nothing_is_said_about_a_rule_without_opa(policies_app: Any, client: AsyncClient) -> None:
    policies_app.state.rule_book = RuleBook(opa_url="http://127.0.0.1:9", http=policies_app.state.shared_http)
    asked = {"rego_rules": _rego(), "examples": [{"operation": "iac.apply"}]}
    for answer in (
        await client.post("/api/v1/policies/try", json=asked),
        await client.post("/api/v1/policies", json={"name": "Quiet Fridays", "rego_rules": _rego()}),
    ):
        assert answer.status_code == 503 and "decision" not in answer.json(), answer.text


async def test_two_rules_of_one_project_need_two_names(client: AsyncClient) -> None:
    project = await client.post("/api/v1/projects", json={"name": "rules", "path": "/srv/rules", "settings": {}})
    where = f"/api/v1/policies?project_id={project.json()['id']}"
    rule = {"name": "Quiet Fridays", "rego_rules": _rego()}
    assert (await client.post(where, json=rule)).status_code == 201
    again = await client.post(where, json=rule)
    assert again.status_code == 422
    assert again.json()["detail"] == "This project has a rule called 'Quiet Fridays' already."


async def test_publishing_by_hand_names_what_the_agents_get(policies_app: Any, client: AsyncClient) -> None:
    published = await client.post("/api/v1/policies/publish")
    assert published.status_code == 202, published.text
    digest = published.json()["digest"]
    assert (await client.get("/api/v1/policies/active-bundle")).json()["digest"] == digest
    assert ("policy_bundle_published", "published by hand") in await _recorded(policies_app, digest)


async def test_the_list_route_enumerates_stored_policies(client: AsyncClient) -> None:
    for name in ("Listed Policy A", "Listed Policy B"):
        created = await client.post("/api/v1/policies", json={"name": name, "rego_rules": _rego()})
        assert created.status_code == 201, created.text

    resp = await client.get("/api/v1/policies?limit=100")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    names = [p["name"] for p in body["policies"]]
    assert "Listed Policy A" in names
    assert "Listed Policy B" in names
    # Newest first, which is what the cursor orders on.
    assert names.index("Listed Policy B") < names.index("Listed Policy A")
    assert body["next_cursor"] is None


async def test_the_list_route_pages_by_cursor_without_repeating_a_row(client: AsyncClient) -> None:
    """A keyset page, and the cursor round-trips through a URL.

    The cursor is base64url rather than `"<iso>|<uuid>"` because an ISO timestamp contains `+00:00`
    and `+` decodes to a space in a query string, so a raw cursor arrives unparseable. Asserted by
    actually sending it as a query parameter rather than by inspecting its shape.
    """
    for name in ("Listed Policy A", "Listed Policy B"):
        assert (await client.post("/api/v1/policies", json={"name": name, "rego_rules": _rego()})).status_code == 201

    first = (await client.get("/api/v1/policies?limit=1")).json()
    assert len(first["policies"]) == 1
    assert first["next_cursor"] is not None

    second = (await client.get(f"/api/v1/policies?limit=1&cursor={first['next_cursor']}")).json()
    assert len(second["policies"]) == 1
    assert second["policies"][0]["id"] != first["policies"][0]["id"]


async def test_a_malformed_cursor_is_a_named_validation_failure(client: AsyncClient) -> None:
    """Not an empty page. An empty page looks like an answer and loops a paging client forever."""
    resp = await client.get("/api/v1/policies?cursor=this-is-not-base64url-of-anything")
    assert resp.status_code == 422, resp.text
    assert "cursor" in resp.text


async def test_the_list_route_filters_by_enabled(client: AsyncClient) -> None:
    created = (
        await client.post("/api/v1/policies", json={"name": "Listed Policy A", "rego_rules": _rego(), "enabled": False})
    ).json()

    disabled = (await client.get("/api/v1/policies?enabled=false&limit=100")).json()
    assert created["id"] in [p["id"] for p in disabled["policies"]]

    enabled = (await client.get("/api/v1/policies?enabled=true&limit=100")).json()
    assert created["id"] not in [p["id"] for p in enabled["policies"]]


async def test_another_tenants_policy_is_neither_listed_nor_readable(
    policies_app: Any, client: AsyncClient, schema_at_head: str
) -> None:
    other_id = uuid.uuid4()
    engine = create_async_engine(schema_at_head)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO policies (id, tenant_id, name, engine, rego_rules, enabled) "
                    "VALUES (:id, :tenant, :name, 'rego', :rego, true)"
                ),
                {"id": other_id, "tenant": OTHER_TENANT, "name": "Other Tenant Policy", "rego": _rego()},
            )
    finally:
        await engine.dispose()

    listed = (await client.get("/api/v1/policies?limit=100")).json()
    assert str(other_id) not in [p["id"] for p in listed["policies"]]

    # Read, write and delete all refuse, and all with the same non-disclosing body.
    read = await client.get(f"/api/v1/policies/{other_id}")
    assert read.status_code == 403, read.text
    forbidden_body = read.json()

    patched = await client.patch(f"/api/v1/policies/{other_id}", json={"enabled": False})
    assert patched.status_code == 403
    deleted = await client.delete(f"/api/v1/policies/{other_id}")
    assert deleted.status_code == 403

    # A policy id that never existed answers identically, which is what makes the 403 useless as an
    # oracle. `instance` and `trace_id` are per-request, so they are excluded from the comparison.
    absent = await client.get(f"/api/v1/policies/{uuid.uuid4()}")
    assert absent.status_code == 403
    strip = ("instance", "trace_id")
    assert {k: v for k, v in absent.json().items() if k not in strip} == {
        k: v for k, v in forbidden_body.items() if k not in strip
    }
