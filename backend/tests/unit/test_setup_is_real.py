# SPDX-License-Identifier: Apache-2.0
"""What `setup.sh` and `setup.cmd` install is the product: no played AI, and no account everybody has the password of."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
import yaml
from src.core.config import Settings

from tests.integration import authentik_provisioning as idp

ROOT = Path(__file__).resolve().parents[3]
LAUNCHERS = ("scripts/start-forgeops.sh", "scripts/start-forgeops.ps1")
FIXTURE = "forgeops-e2e-admin"


@pytest.mark.parametrize("launcher", LAUNCHERS)
def test_an_installation_does_not_play_the_ai(launcher: str) -> None:
    text = (ROOT / launcher).read_text(encoding="utf-8")
    [loaded] = {
        tuple(re.findall(r"docker-compose[\w.-]*\.yml", one)) for one in re.findall(r"-f docker-compose.*", text)
    }
    assert "docker-compose.yml" in loaded
    for name in loaded:
        services = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))["services"]
        for service, what in services.items():
            environment = what.get("environment") or {}
            assert "scripted" not in f"{service} {what.get('command')} {what.get('volumes')}", f"{name}: {service}"
            assert not {"GOOGLE_BASE_URL", "LLM_KEY_GOOGLE"} & set(environment), (
                f"{name}: {service} has an AI of its own"
            )


def test_every_installation_offers_the_agent_that_belongs_to_it() -> None:
    """On Windows the version was only written when there was none, so an updated installation went on offering the old one."""
    release = Settings.model_fields["agent_release_tag"].default
    others, windows = ((ROOT / name).read_text(encoding="utf-8-sig") for name in LAUNCHERS)
    assert f"$IntendedVersion = '{release}'" in windows and f'INTENDED_VERSION="{release}"' in others
    assert "$updates['AGENT_RELEASE_TAG'] = $IntendedVersion" in windows
    assert 'env_set_ AGENT_RELEASE_TAG "$INTENDED_VERSION"' in others
    assert f"AGENT_RELEASE_TAG={release}\n" in (ROOT / ".env.example").read_text(encoding="utf-8")


class PretendAuthentik:
    """The part of Authentik's API that provisioning uses, with its accounts in memory."""

    def __init__(self, **accounts: bool) -> None:
        self.users = {
            name.replace("_", "-"): {"pk": n, "is_active": on} for n, (name, on) in enumerate(accounts.items())
        }
        self.passwords: dict[str, str] = {}
        #: What the provider asks of ForgeOps itself.
        self.client = idp.CLIENT_CREDENTIAL

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, asked = request.url.path, parse_qs(request.url.query.decode())
        body = json.loads(request.content or b"{}")
        if path == "/api/v3/core/users/" and request.method == "GET":
            found = [{"username": n, **u} for n, u in self.users.items() if n == asked["username"][0]]
            return httpx.Response(200, json={"results": found})
        if path == "/api/v3/core/users/":
            self.users[body["username"]] = {"pk": len(self.users), "is_active": body["is_active"]}
            return httpx.Response(201, json={"pk": self.users[body["username"]]["pk"]})
        self.client = body.get("client_" + "secret", self.client)
        if match := re.fullmatch(r"/api/v3/core/users/(\d+)/(set_password/)?", path):
            [name] = [n for n, u in self.users.items() if u["pk"] == int(match[1])]
            if match[2]:
                self.passwords[name] = body["password"]
            else:
                self.users[name].update({key: body[key] for key in body if key == "is_active"})
            return httpx.Response(200, json={})
        return httpx.Response(
            200, json={"pk": "one", "results": [{"pk": "one", "name": "one", "scope_name": "forgeops"}]}
        )

    def can_sign_in(self) -> set[str]:
        return {name for name, user in self.users.items() if user["is_active"]}


def _provision(monkeypatch: pytest.MonkeyPatch, authentik: PretendAuthentik, **environment: str) -> int:
    class Api(idp.AuthentikApi):
        def __init__(self, base_url: str, token: str) -> None:
            super().__init__(base_url, token)
            self._http = httpx.Client(base_url=base_url, transport=httpx.MockTransport(authentik))

    for name in ("FORGEOPS_DEV_USERNAME", "FORGEOPS_DEV_PASSPHRASE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {"AUTHENTIK_BOOTSTRAP_TOKEN": "of-this-test", **environment}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(idp, "AuthentikApi", Api)
    spec = importlib.util.spec_from_file_location("provision", ROOT / "scripts/ci/provision-authentik.py")
    assert spec is not None and spec.loader is not None
    script: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return int(script.main())


def test_an_installation_has_no_account_with_a_published_password(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    authentik = PretendAuthentik()
    own = {"FORGEOPS_DEV_USERNAME": "sam", "FORGEOPS_DEV_PASSPHRASE": "made-for-this-computer"}
    assert _provision(monkeypatch, authentik, **own) == 0
    assert authentik.can_sign_in() == {"sam", "sam-developer", "sam-viewer"}
    assert set(authentik.passwords.values()) == {"made-for-this-computer"}
    assert "E2E_OIDC_USERNAME=sam" in capsys.readouterr().out


def test_every_installation_has_a_client_of_its_own(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    """What ForgeOps shows its own Authentik was one constant for everybody, and it stands in this repository."""
    name = "OIDC_CLIENT_" + "SECRET"

    def set_up(login: str) -> tuple[str, str]:
        authentik = PretendAuthentik()
        assert _provision(monkeypatch, authentik, FORGEOPS_DEV_USERNAME="sam", FORGEOPS_DEV_PASSPHRASE=login) == 0
        [told] = [line.partition("=")[2] for line in capsys.readouterr().out.splitlines() if line.startswith(name)]
        return told, authentik.client

    told, kept = set_up("made-for-this-computer")
    assert told == kept, "ForgeOps and its Authentik have to agree"
    assert told != idp.CLIENT_CREDENTIAL and len(told) >= 32
    assert set_up("made-for-this-computer")[0] == told, "setting it up again must not lock anybody out"
    assert set_up("made-for-another-one")[0] != told


def test_one_that_was_made_earlier_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    authentik = PretendAuthentik(forgeops_e2e_admin=True)
    own = {"FORGEOPS_DEV_USERNAME": "sam", "FORGEOPS_DEV_PASSPHRASE": "made-for-this-computer"}
    assert _provision(monkeypatch, authentik, **own) == 0
    assert FIXTURE not in authentik.can_sign_in()


def test_half_an_account_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    authentik = PretendAuthentik()
    assert _provision(monkeypatch, authentik, FORGEOPS_DEV_USERNAME="sam") == 1
    assert authentik.can_sign_in() == set()


def test_the_browser_tests_get_their_account(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    authentik = PretendAuthentik()
    assert _provision(monkeypatch, authentik) == 0
    assert authentik.can_sign_in() == {FIXTURE}
    assert f"E2E_OIDC_USERNAME={FIXTURE}" in capsys.readouterr().out
