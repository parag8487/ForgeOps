# SPDX-License-Identifier: Apache-2.0
"""Cerbos for the tests that are about something else: a transport that answers from the real policy files.

It knows as much of the policy language as `policies/cerbos` uses. `test_cerbos_matrix.py` and `test_roles.py` ask the real
one when `FORGEOPS_TEST_CERBOS_URL` names it, as it does in CI, and then nothing here is used.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import yaml
from src.auth.cerbos import CerbosClient

_POLICIES = Path(__file__).resolve().parents[3] / "policies" / "cerbos"


@cache
def _rules() -> dict[str, list[dict[str, Any]]]:
    found = {}
    for path in _POLICIES.glob("*.yaml"):
        for document in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if isinstance(document, dict) and "resourcePolicy" in document:
                found[document["resourcePolicy"]["resource"]] = document["resourcePolicy"]["rules"]
    return found


def _is(rule: dict[str, Any], who: dict[str, Any], about: dict[str, Any]) -> bool:
    attributes = about.get("attr") or {}
    derived = {
        "owner": attributes.get("owner_id") == who["id"],
        "member": who["id"] in (attributes.get("member_ids") or []),
    }
    if not set(rule.get("roles", [])) & set(who["roles"]) and not any(derived[d] for d in rule.get("derivedRoles", [])):
        return False
    # The one condition there is: approving what one has made oneself.
    own = attributes.get("created_by") == who["id"] and attributes.get("self_approval_allowed") is not True
    return own if "condition" in rule else True


def _answer(request: httpx.Request) -> httpx.Response:
    if request.method == "GET":
        return httpx.Response(200, json={"status": "SERVING"})
    asked = json.loads(request.content)
    results = []
    for one in asked["resources"]:
        effects = {}
        for action in one["actions"]:
            fits = [
                rule["effect"]
                for rule in _rules().get(one["resource"]["kind"], [])
                if action in rule["actions"] and _is(rule, asked["principal"], one["resource"])
            ]
            allowed = "EFFECT_ALLOW" in fits and "EFFECT_DENY" not in fits
            effects[action] = "EFFECT_ALLOW" if allowed else "EFFECT_DENY"
        results.append({"resource": one["resource"], "actions": effects})
    return httpx.Response(200, json={"results": results})


def cerbos_from_the_policy_files() -> CerbosClient:
    return CerbosClient("http://cerbos.test", http=httpx.AsyncClient(transport=httpx.MockTransport(_answer)))
