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
    loaded = set(re.findall(r"-f (docker-compose[\w.-]*\.yml)", text))
    # Somebody's own, written by scripts/share-disk.py for one computer.
    loaded.discard("docker-compose.disk.yml")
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
        #: Where the provider may send people back to, where its tile leads, and where Authentik sends who asks for nothing.
        self.provider: dict[str, Any] = {
            "pk": "one",
            "redirect_uris": [{"matching_mode": "strict", "url": idp.REDIRECT_URL}],
        }
        self.application: dict[str, Any] = {"pk": "one", "slug": idp.APP_SLUG, "meta_launch_url": ""}
        self.brand: dict[str, Any] = {"brand_uuid": "one", "default": True, "default_application": None}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, asked = request.url.path, parse_qs(request.url.query.decode())
        body = json.loads(request.content or b"{}")
        for prefix, kept in (
            ("/api/v3/providers/oauth2/", self.provider),
            ("/api/v3/core/applications/", self.application),
            ("/api/v3/core/brands/", self.brand),
        ):
            if path.startswith(prefix):
                self.client = body.pop("client_" + "secret", self.client)
                kept.update(body)
                return httpx.Response(200, json=kept if path != prefix else {"results": [kept]})
        if path == "/api/v3/core/users/" and request.method == "GET":
            found = [{"username": n, **u} for n, u in self.users.items() if n == asked["username"][0]]
            return httpx.Response(200, json={"results": found})
        if path == "/api/v3/core/users/":
            self.users[body["username"]] = {
                "pk": len(self.users),
                "is_active": body["is_active"],
                "type": body["type"],
            }
            return httpx.Response(201, json={"pk": self.users[body["username"]]["pk"]})
        if match := re.fullmatch(r"/api/v3/core/users/(\d+)/(set_password/)?", path):
            [name] = [n for n, u in self.users.items() if u["pk"] == int(match[1])]
            if match[2]:
                self.passwords[name] = body["password"]
            else:
                self.users[name].update({key: body[key] for key in body if key in ("is_active", "type")})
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

    monkeypatch.delenv("E2E_OIDC_REDIRECT_URL", raising=False)
    for end in ("USERNAME", "PASS" + "PHRASE"):
        monkeypatch.delenv(f"FORGEOPS_DEV_{end}", raising=False)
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


OF_SAM = {
    "FORGEOPS_DEV_USERNAME": "sam",
    "FORGEOPS_DEV_PASSPHRASE": "made-for-this-computer",
    "E2E_OIDC_REDIRECT_URL": "http://localhost:18000/api/v1/auth/callback",
}


def test_authentik_leads_back_to_forgeops(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its tile led to `http://testserver`, the address of a test, because nobody had told it where ForgeOps is."""
    authentik = PretendAuthentik()
    assert _provision(monkeypatch, authentik, **OF_SAM) == 0
    assert [one["url"] for one in authentik.provider["redirect_uris"]] == [OF_SAM["E2E_OIDC_REDIRECT_URL"]]
    assert authentik.application["meta_launch_url"] == "http://localhost:18000/api/v1/auth/login"


def test_whoever_signs_in_does_not_end_on_the_dashboard_of_authentik(monkeypatch: pytest.MonkeyPatch) -> None:
    """ "Not you?" on the login page forgets where the person came from. Authentik then sends accounts from outside to the
    application of the brand, and all others to its own dashboard."""
    authentik = PretendAuthentik(sam=True)
    assert _provision(monkeypatch, authentik, **OF_SAM) == 0
    assert authentik.brand["default_application"] == "one"
    assert {name: user["type"] for name, user in authentik.users.items()} == dict.fromkeys(
        ("sam", "sam-developer", "sam-viewer"), "external"
    )


def test_who_looks_after_authentik_keeps_its_dashboard(monkeypatch: pytest.MonkeyPatch) -> None:
    authentik = PretendAuthentik(sam=True)
    authentik.users["sam"].update(is_superuser=True, type="internal")
    assert _provision(monkeypatch, authentik, **OF_SAM) == 0
    assert authentik.users["sam"]["type"] == "internal"


def test_another_application_somebody_chose_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    authentik = PretendAuthentik()
    authentik.brand["default_application"] = "chosen"
    assert _provision(monkeypatch, authentik, **OF_SAM) == 0
    assert authentik.brand["default_application"] == "chosen"
    assert {user["type"] for user in authentik.users.values()} == {"internal"}


def test_half_an_account_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    authentik = PretendAuthentik()
    assert _provision(monkeypatch, authentik, FORGEOPS_DEV_USERNAME="sam") == 1
    assert authentik.can_sign_in() == set()


def test_the_browser_tests_get_their_account(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    authentik = PretendAuthentik()
    assert _provision(monkeypatch, authentik) == 0
    assert authentik.can_sign_in() == {FIXTURE}
    assert f"E2E_OIDC_USERNAME={FIXTURE}" in capsys.readouterr().out


def test_the_setup_waits_for_what_authentik_makes_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its worker makes the flows, the scopes and the key in the background, in any order. Coming early is no reason to give up."""
    there: list[str] = []
    made: dict[str, Any] = {}
    to_come = ["flow", "scopes", "key"]

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST":
            made[path] = json.loads(request.content)
            return httpx.Response(201, json={"pk": "new"})
        rows: list[dict[str, Any]] = []
        if "flows" in path and "flow" in there:
            rows = [
                {"slug": slug, "pk": slug}
                for slug in ("default-provider-authorization-implicit-consent", "default-provider-invalidation-flow")
            ]
        if "propertymappings" in path and "scopes" in there:
            rows = [
                {"pk": name, "name": name, "scope_name": name}
                for name in ("openid", "email", "profile", "offline_access")
            ]
        if "certificatekeypairs" in path and "key" in there:
            rows = [{"pk": "the-key"}]
        return httpx.Response(200, json={"results": rows})

    monkeypatch.setattr(idp.time, "sleep", lambda _: there.append(to_come.pop(0)))
    api = idp.AuthentikApi("http://authentik", "token")
    api._http = httpx.Client(base_url="http://authentik", transport=httpx.MockTransport(answer))
    api.ensure_provider_and_application()

    assert there == ["flow", "scopes", "key"]
    assert made["/api/v3/providers/oauth2/"]["signing_key"] == "the-key"

    there.clear()
    monkeypatch.setattr(idp, "PATIENCE_SECONDS", 0.0)
    with pytest.raises(AssertionError, match="is the worker running|is it running"):
        api.ensure_provider_and_application()


def test_no_health_check_needs_the_internet() -> None:
    """`inngest version` reports to its maker and waits for the answer. On a normal connection the setup gave up on it."""
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert services["inngest"]["healthcheck"]["test"] == ["CMD", "inngest", "--version"]
    for name, what in services.items():
        asked = " ".join(map(str, (what.get("healthcheck") or {}).get("test", [])))
        for address in re.findall(r"https?://([\w.-]+)", asked):
            assert address in {"127.0.0.1", "localhost"}, f"{name} asks {address}"
