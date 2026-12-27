# SPDX-License-Identifier: Apache-2.0
"""One run and several places: what is shown of each, what goes on when one fails, and why a build failed."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from src.core.where_it_is import in_words, places_of
from src.deployments.autonomous_gates import evaluate_g7_verification, execute_vercel_deploy
from src.deployments.autonomous_schemas import DeploymentStrategy
from src.deployments.build_log import reason_in, vercel_output
from src.deployments.plan_delivery import continue_from
from src.deployments.several_places import did_not_work, how_it_ended, same_place_after, the_others

from tests.unit.test_autonomous_gates import MockAsyncSession, _create_test_run

STEPS: list[dict[str, Any]] = [
    {"kind": "docker", "title": "Run it here", "files": ["Dockerfile"]},
    {"kind": "vercel", "title": "Put it online", "files": ["vercel.json"], "settings": {"directory": "shop"}},
    {"kind": "github", "title": "Send it to GitHub", "files": []},
    {"kind": "manual", "title": "Point the domain at it"},
    {"kind": "opentofu", "title": "The network"},
    {"kind": "opentofu", "title": "The service"},
]
NAMES = ["deliver_1", "vercel_deploy", "github_release", "deliver_5", "deliver_6"]
#: What Vercel printed when the owner's project failed on 2026-12-27, shortened.
PRINTED = """Cloning completed
npm warn deprecated inflight@1.0.6: This module is not supported
added 512 packages, 3 vulnerabilities
Creating an optimized production build ...
Failed to compile.
./node_modules/ably/build/ably-node.js
Syntax error: 'super' keyword outside a method
> Build failed because of webpack errors
Error: Command "npm run build" exited with 1"""


def _run(steps: list[dict[str, Any]] = STEPS) -> Any:
    return SimpleNamespace(configuration={"plan_steps": steps})


def _stages(*states: str, **known: dict[str, Any]) -> list[Any]:
    return [
        SimpleNamespace(
            stage_name=name,
            status=state,
            position=n,
            stage_metadata=known.get(name, {}),
            error_message="It broke.\nHere.",
        )
        for n, (name, state) in enumerate(zip(NAMES, states, strict=True), start=4)
    ]


def test_every_place_is_a_line_with_its_state_and_its_links() -> None:
    stages = _stages(
        "succeeded", "running", "succeeded", "failed", "pending",
        deliver_1={"address": "http://localhost:3000"},
        vercel_deploy={"deployment_url": "https://shop-x1.vercel.app", "inspector_url": "https://vercel.com/me/shop/x1"},
        github_release={"repository": "me/shop", "commit_url": "https://github.com/me/shop/commit/abc"},
    )  # fmt: skip
    here, vercel, github, network, service = places_of(STEPS, stages)
    assert here["state"] == "online" and here["links"] == [{"label": "localhost:3000", "url": "http://localhost:3000"}]
    assert vercel["state"] == "working"
    assert [one["label"] for one in vercel["links"]] == ["Build log"], (
        "an address that does not answer yet is not shown"
    )
    assert github["state"] == "sent"
    assert [one["url"] for one in github["links"]] == [
        "https://github.com/me/shop",
        "https://github.com/me/shop/commit/abc",
    ]
    assert network["error"].startswith("It broke") and service["state"] == "waiting"
    said = in_words([here, vercel, github, network, service])
    assert "[localhost:3000](http://localhost:3000)" in said and "- AWS: did not work. It broke." in said
    assert places_of([{"kind": "docker", "not_asked": True}], stages) == []


def test_a_site_that_is_online_shows_the_address_people_use() -> None:
    known = {"alias": "shop.vercel.app", "deployment_url": "https://shop-x1.vercel.app"}
    states = ("succeeded", "succeeded", "pending", "pending", "pending")
    vercel = places_of(STEPS, _stages(*states, vercel_deploy=known))[1]
    assert vercel["links"][0] == {"label": "shop.vercel.app", "url": "https://shop.vercel.app"}


def test_what_goes_on_when_one_place_does_not_work() -> None:
    run = _run()
    stages = _stages("succeeded", "failed", "pending", "pending", "pending")
    assert [s.stage_name for s in the_others(run, stages, stages[1])] == [
        "deliver_1",
        "github_release",
        "deliver_5",
        "deliver_6",
    ]
    cloud = _stages("failed", "failed", "failed", "failed", "pending")
    assert the_others(run, cloud, cloud[3]) == [], "the service needs the network, so there is no hope left"
    assert [s.stage_name for s in same_place_after(run, cloud, cloud[3])] == ["deliver_6"]
    assert [s.stage_name for s in did_not_work(stages)] == ["vercel_deploy"]
    ended = _stages("succeeded", "failed", "succeeded", "failed", "skipped")
    assert how_it_ended(run, ended).startswith("2 of 5 places did not work.\n- this computer")
    none = _stages("failed", "failed", "failed", "failed", "skipped")
    assert how_it_ended(run, none).startswith("4 of 5"), "what was not tried is not called broken"


def test_after_a_repair_vercel_is_only_repeated_for_what_it_has() -> None:
    run, stages = _run(), _stages("succeeded", "succeeded", "running", "pending", "pending")
    assert continue_from(run, stages, 3, ["vercel.json"]) == 1
    assert continue_from(run, stages[:2] + stages[3:], 2, ["Dockerfile"]) == 0
    stages[0].status = "failed"
    assert continue_from(run, stages, 2, ["Dockerfile"]) == 2, "Vercel has nothing of a Dockerfile"
    assert continue_from(run, stages, 2, ["shop/next.config.js"]) == 1


def test_the_reason_is_found_in_the_output() -> None:
    reason = reason_in(PRINTED)
    assert reason.startswith("Failed to compile.") and "'super' keyword outside a method" in reason
    assert "vulnerabilities" not in reason
    assert reason_in("Building\n\x1b[31mERROR: x is missing\x1b[0m\n") == "ERROR: x is missing"
    assert reason_in("Compiled with 0 errors\nDone") == ""


async def test_no_output_is_no_new_error() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as client:
        assert await vercel_output(client, {}, "dpl_1") == ""
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"a": 1}))) as client:
        assert await vercel_output(client, {}, "dpl_1") == ""


# ─── what is sent to Vercel, and what comes back ──────────────────────────────


@pytest.fixture
def allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr("src.deployments.autonomous_gates.permission_to_publish", yes)


async def _to_vercel(folder: Path, *, state: str = "READY", directory: str = "shop") -> tuple[Any, dict[str, Any]]:
    session, sent = MockAsyncSession(), {}
    steps = [{"kind": "vercel", "title": "Put it online", "settings": {"directory": directory}}]
    run = await _create_test_run(
        session,
        DeploymentStrategy.VERCEL_ONLY,
        config_overrides={"dry_run": False, "simulation_mode": False, "plan_steps": steps},
    )

    def vercel(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            return httpx.Response(200, json=[{"type": "stdout", "text": line} for line in PRINTED.splitlines()])
        if request.method == "POST" and "/v13/deployments" in request.url.path:
            sent.update(json.loads(request.content))
        return httpx.Response(
            200, json={"id": "dpl_1", "url": "shop.vercel.app", "readyState": state, "errorMessage": "flock buildah"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(vercel)) as client:
        context = {"vercel_token": "tok", "workspace_path": str(folder), "http_client": client}
        return await execute_vercel_deploy(session, run, context=context), sent


def _project(folder: Path, **root: str) -> Path:
    (folder / "shop").mkdir()
    (folder / "shop" / "package.json").write_text(json.dumps({"dependencies": {"next": "15"}}), encoding="utf-8")
    (folder / "shop" / "Dockerfile").write_text("FROM node:22", encoding="utf-8")
    (folder / "Dockerfile").write_text("FROM node:22", encoding="utf-8")
    for name, body in root.items():
        (folder / name.replace("_", ".")).write_text(body, encoding="utf-8")
    return folder


async def test_vercel_gets_the_folder_the_plan_names_and_no_dockerfile(tmp_path: Path, allowed: None) -> None:
    """An old Dockerfile lay in the root, so Vercel once built that image instead of the site in the folder below."""
    result, sent = await _to_vercel(_project(tmp_path))
    assert result.passed and [one["file"] for one in sent["files"]] == ["package.json"]
    assert sent["projectSettings"] == {"framework": "nextjs"}


async def test_an_application_that_shares_packages_is_sent_with_its_neighbours(tmp_path: Path, allowed: None) -> None:
    result, sent = await _to_vercel(_project(tmp_path, package_json=json.dumps({"workspaces": ["shop"]})))
    assert result.passed and {one["file"] for one in sent["files"]} == {"package.json", "shop/package.json"}
    assert sent["projectSettings"] == {"framework": "nextjs", "rootDirectory": "shop"}


async def test_a_failed_build_comes_back_with_its_whole_output(tmp_path: Path, allowed: None) -> None:
    result, _ = await _to_vercel(_project(tmp_path), state="ERROR")
    assert not result.passed and "'super' keyword outside a method" in result.message
    assert "output" not in result.details, "it is long, and it stands in the log"


@pytest.mark.parametrize("answer", [401, 302])
async def test_a_trial_version_behind_vercels_login_counts_as_online(answer: int) -> None:
    """Vercel shows it only to people signed in to the account. The site itself has to be open to everybody."""

    def vercel(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.vercel.com":
            return httpx.Response(200, json={"readyState": "READY", "url": "shop-x1.vercel.app"})
        if request.url.host == "vercel.com":
            return httpx.Response(200, text="Log in to Vercel")
        headers = {"set-cookie": "_vercel_sso_nonce=abc", "location": "https://vercel.com/sso-api?url=x"}
        return httpx.Response(answer, headers=headers)

    for production, verdict in ((False, "verified"), (True, "failed")):
        session = MockAsyncSession()
        wanted = {"project_name": "shop", "production_deploy": production}
        run = await _create_test_run(
            session,
            DeploymentStrategy.VERCEL_ONLY,
            config_overrides={"dry_run": False, "simulation_mode": False, "vercel_config": wanted},
        )
        stage = next(s for s in run.stages if s.stage_name == "vercel_deploy")
        stage.status, stage.stage_metadata = "succeeded", {"deployment_id": "dpl_1", "live": True}
        async with httpx.AsyncClient(transport=httpx.MockTransport(vercel)) as client:
            context = {"live": True, "vercel_token": "tok", "http_client": client}
            result = await evaluate_g7_verification(session, run, context=context)
        assert result.details["targets"]["vercel"] == verdict
