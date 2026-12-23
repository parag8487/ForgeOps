# SPDX-License-Identifier: Apache-2.0
"""The rules an organisation writes itself: checked, tried and in force, in the OPA that really decides."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from src.core.rule_port import CHANGES, InvalidRuleError, RuleAnswer, RulesUnavailableError, Situation
from src.governance.policy import PolicySourceUnavailableError
from src.policies.opa import OpaGovernancePolicy, name_of
from src.policies.rules import RuleBook

from .opa_server import GOVERNANCE_POLICY_DIR, opa_server

QUIET_FRIDAYS = """default decision := "allow"

decision := "deny" if {
	time.weekday(time.parse_rfc3339_ns(input.now_rfc3339)) == "Friday"
	input.operation in {"deployment.apply_manifests", "iac.apply"}
	input.environment == "production"
}

reason := "Nobody is there on Saturday."
"""

FRIDAY, MONDAY = "2026-12-25T16:00:00Z", "2026-12-21T16:00:00Z"


@pytest.fixture(scope="module")
def opa() -> Iterator[str]:
    with opa_server(GOVERNANCE_POLICY_DIR, preset_env=None) as url:
        yield url


@pytest_asyncio.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(timeout=20) as client:
        yield client


@pytest.fixture
def book(opa: str, http: httpx.AsyncClient) -> RuleBook:
    return RuleBook(opa_url=opa, http=http)


async def test_a_rule_is_tried_on_examples_and_leaves_nothing_behind(
    book: RuleBook, opa: str, http: httpx.AsyncClient
) -> None:
    await book.check(QUIET_FRIDAYS)
    said = await book.try_out(
        QUIET_FRIDAYS,
        [
            Situation("iac.apply", "production", FRIDAY),
            Situation("iac.apply", "production", MONDAY),
            Situation("iac.apply", "staging", FRIDAY),
            Situation("changeset.apply", None, FRIDAY, (("main.tf", "modify"),)),
        ],
    )
    assert [a.decision for a in said] == ["deny", "allow", "allow", "allow"]
    assert said[0] == RuleAnswer("deny", "Nobody is there on Saturday.")
    left = [p["id"] for p in (await http.get(f"{opa}/v1/policies")).json()["result"]]
    assert [one for one in left if not one.endswith(".rego")] == []


async def test_a_rule_that_can_not_be_one_is_refused_in_words(book: RuleBook) -> None:
    async def complaint(text: str) -> str:
        with pytest.raises(InvalidRuleError) as refused:
            await book.check(text)
        return str(refused.value)

    assert (await complaint('default decision := "allow"\n\ndecision := "deny" if {')).startswith("Line 3: ")
    with_package = 'package mine\n\ndefault decision := "allow"\n\ndecision := deny if input.environment == "x"\n'
    assert "Line 5: var deny is unsafe" in await complaint(with_package)
    silent = await complaint('decision := "deny" if input.environment == "production"')
    assert silent.startswith(f"It has no answer when {CHANGES['changeset.apply']}. Give it one")
    one_of = "allow, deny, require_approval, require_second_person"
    assert await complaint('decision := "no"') == f"Its decision is 'no'. It must be one of: {one_of}."
    ask_somebody = (
        'default decision := "allow"\ndecision := "deny" if '
        'http.send({"method": "get", "url": "http://10.0.0.1/"}).status_code == 200'
    )
    assert await complaint(ask_somebody) == "It uses http.send. It must not call anything over the network."
    assert "must not read how the server is set up" in await complaint("decision := opa.runtime().env.HOME")
    outside = 'default decision := "allow"\ndecision := "deny" if data.forgeops.governance.schedule.allow'
    assert (await complaint(outside)).startswith("It uses data.forgeops.governance.schedule.allow. A rule sees only")
    circle = await complaint('decision := "deny" if count(data.forgeops.rules) > 3')
    assert circle == "Line 1: rule decision is recursive: decision -> decision"


async def test_a_decision_takes_the_rules_along(book: RuleBook, opa: str, http: httpx.AsyncClient) -> None:
    policy = OpaGovernancePolicy(opa_url=opa, http=http, rules=book)
    rules = [{"name": "Quiet Fridays", "text": QUIET_FRIDAYS}]

    async def decide(**more: Any) -> tuple[str, str | None, str]:
        asked = {"operation": "iac.apply", "environment": "production", "now": FRIDAY, "rules": rules, **more}
        said = await policy.evaluate(payload=asked)
        return said.result, said.rule_id, said.reason

    refused = ("deny", "rules.refused", "Quiet Fridays: Nobody is there on Saturday.")
    assert await decide() == refused
    assert (await decide(now=MONDAY))[:2] == ("allow", "governance.allow")
    assert (await decide(rules=[]))[:2] == ("allow", "governance.allow"), "a rule of somebody else is not asked"
    # OPA was started again and has forgotten everything that was not on its disk.
    (await http.delete(f"{opa}/v1/policies/{name_of(QUIET_FRIDAYS)}")).raise_for_status()
    assert await decide() == refused

    broken = [{"name": "Old one", "text": "decision = deny"}]
    assert (await decide(rules=broken))[1:] == ("rules.no_answer", 'the rule "Old one" gives no answer')


async def test_without_opa_nothing_is_permitted(http: httpx.AsyncClient) -> None:
    nobody = "http://127.0.0.1:9"
    book = RuleBook(opa_url=nobody, http=http)
    with pytest.raises(RulesUnavailableError):
        await book.check(QUIET_FRIDAYS)
    asked = {"operation": "iac.apply", "now": MONDAY, "rules": [{"name": "x", "text": QUIET_FRIDAYS}]}
    for rules in (book, None):
        with pytest.raises(PolicySourceUnavailableError):
            await OpaGovernancePolicy(opa_url=nobody, http=http, rules=rules).evaluate(payload=asked)
