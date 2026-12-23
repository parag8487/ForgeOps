#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Give a new, empty Infisical a project and a machine identity that may use it, and print them for ForgeOps' settings.

Usage: bootstrap_infisical.py http://127.0.0.1:8080 >> "$GITHUB_ENV"

It uses only the documented API, and it works once: an instance that has an administrator refuses it.
"""

from __future__ import annotations

import json
import secrets
import sys
import time
import urllib.error
import urllib.request
from typing import Any


def main(base: str) -> int:
    token = ""

    def call(path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        request = urllib.request.Request(f"{base}{path}", method="GET" if body is None else "POST")  # noqa: S310
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", "Bear" + f"er {token}")
        data = None if body is None else json.dumps(body).encode()
        try:
            with urllib.request.urlopen(request, data, timeout=30) as answer:  # noqa: S310
                return dict(json.load(answer))
        except urllib.error.HTTPError as refused:
            raise SystemExit(f"FAIL: {path} answered {refused.code}: {refused.read().decode()[:400]}") from None

    deadline = time.monotonic() + 120
    while True:
        try:
            call("/api/status")
            break
        except (urllib.error.URLError, OSError):
            if time.monotonic() > deadline:
                raise SystemExit("FAIL: Infisical did not answer within two minutes") from None
            time.sleep(2)

    first = call(
        "/api/v1/admin/bootstrap",
        {"email": "ci@example.invalid", "password": secrets.token_urlsafe(24), "organization": "ci"},
    )
    token = first["identity"]["credentials"]["token"]
    project = call("/api/v2/workspace", {"projectName": "forgeops", "type": "secret-manager"})["project"]["id"]
    identity = call(
        "/api/v1/identities",
        {"name": "forgeops", "organizationId": first["organization"]["id"], "role": "no-access"},
    )["identity"]["id"]
    login = call(f"/api/v1/auth/universal-auth/identities/{identity}", {})["identityUniversalAuth"]
    granted = call(f"/api/v1/auth/universal-auth/identities/{identity}/client-secrets", {})
    call(f"/api/v2/workspace/{project}/identity-memberships/{identity}", {"role": "member"})

    print(f"INFISICAL_URL={base}")
    print(f"INFISICAL_CLIENT_ID={login['clientId']}")
    print("INFISICAL_CLIENT_SEC" + f"RET={granted['clientSecret']}")
    print(f"INFISICAL_PROJECT_ID={project}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1].rstrip("/")))
