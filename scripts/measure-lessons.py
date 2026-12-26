#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Do lessons help? Deploys the same projects twice on this computer, with lessons and without, and counts the repairs.

    python scripts/measure-lessons.py --agent bin/forgeops-agent samples/shop samples/clinic

It needs a running ForgeOps with a model, Docker, and an agent binary. Every folder is copied for each side, so neither finds
the files of the other. The side with lessons goes first: the repairs of the other one would otherwise teach it the answers.
Everything is taken down afterwards. A project costs 10 to 30 requests to the model.

FORGEOPS_TOKEN is the access token, if the installation asks for one. Nothing secret is written to the result.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SCHEME = "Bearer"
OVER = {"succeeded", "failed", "cancelled", "rolled_back"}


class Installation:
    def __init__(self, api: str) -> None:
        self.api = api.rstrip("/")
        token = os.environ.get("FORGEOPS_TOKEN", "")
        self.headers = {"content-type": "application/json"}
        if token:
            self.headers["authorization"] = " ".join((SCHEME, token))

    def __call__(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.api + path, method=method, data=data, headers=self.headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310 - the address the user gave
                text = answer.read().decode()
        except urllib.error.HTTPError as error:
            sys.exit(f"{method} {path}: {error.code} {error.read().decode(errors='replace')[:400]}")
        return json.loads(text) if text else None


def deploy(ask: Installation, agent: Path, sample: Path, *, lessons: bool, minutes: float) -> dict[str, Any]:
    """One project from nothing to an end, and away again."""
    home = Path(tempfile.mkdtemp(prefix="forgeops-measure-"))
    workspace, name = home / sample.name, f"{sample.name}-{'with' if lessons else 'without'}"
    shutil.copytree(sample, workspace, ignore=shutil.ignore_patterns(".git", "node_modules", ".venv"))
    started = time.monotonic()
    project = ask("POST", "/projects", {"name": name, "path": str(workspace), "settings": {}})["id"]
    code = ask("POST", "/agents/pairing-codes", {"project_id": project})["code"]
    socket = ask.api.replace("http", "ws", 1) + "/ws/agent"
    log = (home / "agent.log").open("w", encoding="utf-8")
    process = subprocess.Popen(  # noqa: S603 - the binary the user named
        [
            str(agent),
            "connect",
            "--code",
            code,
            "--project",
            project,
            "--workspace",
            str(workspace),
            "--backend",
            socket,
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=os.environ
        | {
            "AGENT_STATE_DIR": str(home / "state"),
            "AGENT_CREDENTIAL_STORE": "file",
            "AGENT_WORKSPACE_ROOT": str(workspace),
            "AGENT_BACKEND_WSS_URL": socket,
        },
    )
    try:
        time.sleep(8)
        run = ask("POST", f"/projects/{project}/autonomous-deploy", {"strategy": "docker_only", "lessons": lessons})[
            "id"
        ]
        ask("POST", f"/projects/{project}/autonomous-deploy/{run}/start")
        state = "pending"
        while state not in OVER and time.monotonic() - started < minutes * 60:
            time.sleep(3)
            state = str(ask("GET", f"/projects/{project}/autonomous-deploy/{run}")["status"])
        tried = ask("GET", f"/projects/{project}/deployments")["deployments"]
        failed = sum(1 for one in tried if one["status"] in {"failed", "degraded"})
        for one in tried[:1]:
            environments = ask("GET", f"/projects/{project}/environments")
            named = environments["environments"] if isinstance(environments, dict) else environments
            wanted = next((e["name"] for e in named if e["id"] == one["environment_id"]), "")
            ask("POST", f"/projects/{project}/deployments/{one['id']}/take-down", {"confirm": wanted})
            time.sleep(15)
        return {
            "project": sample.name,
            "lessons": lessons,
            "ended": state if state in OVER else "gave up waiting",
            "repairs": failed,
            "seconds": round(time.monotonic() - started),
        }
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()
        shutil.rmtree(home, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploys the same projects with lessons and without, and compares.")
    parser.add_argument("samples", nargs="+", type=Path, help="folders of projects")
    parser.add_argument("--agent", type=Path, required=True, help="the agent's binary")
    parser.add_argument("--api", default="http://localhost:8000/api/v1")
    parser.add_argument("--minutes", type=float, default=20, help="how long to wait for one deployment")
    parser.add_argument("--out", type=Path, default=Path("reports/lessons-measured.json"))
    given = parser.parse_args()
    if missing := [str(one) for one in given.samples if not one.is_dir()]:
        parser.error(f"not a folder: {', '.join(missing)}")
    if not given.agent.is_file():
        parser.error(f"no agent at {given.agent}")
    ask = Installation(given.api)
    known = [one for one in ask("GET", "/lessons")["lessons"] if one["state"] == "in_use"]
    print(f"{len(known)} lessons in use")
    results = []
    for lessons in (True, False):
        for sample in given.samples:
            results.append(deploy(ask, given.agent.resolve(), sample.resolve(), lessons=lessons, minutes=given.minutes))
            print(json.dumps(results[-1]), flush=True)
    for lessons in (True, False):
        side = [one for one in results if one["lessons"] is lessons]
        ran = [one for one in side if one["ended"] == "succeeded"]
        first = sum(1 for one in ran if not one["repairs"])
        print(
            f"{'with' if lessons else 'without':>8} lessons: {len(ran)} of {len(side)} ran, "
            f"{first} at the first attempt, {sum(one['repairs'] for one in side)} repairs"
        )
    given.out.parent.mkdir(parents=True, exist_ok=True)
    given.out.write_text(json.dumps({"lessons_in_use": len(known), "runs": results}, indent=2) + "\n", encoding="utf-8")
    if not known:
        print("There were no lessons to use, so every difference here is chance.")
    print(f"Written to {given.out}. A few projects show a direction and no proof.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
