#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A day with a real agent, on this computer and against the ForgeOps that runs here.

It connects with the one command the page shows, sends the files, writes what was approved, is ended the hard way as by a power
cut, comes back without a new code, and goes on with another project. Each of these had failed on somebody's computer once.

The agent uses what the system has for keys: the keychain of a Mac, the Credential Manager of Windows, and on a Linux without a
desktop a file. It gets a state folder of its own, so an agent that is connected on this computer already is left alone.

    python3 scripts/ci/agent-day-proof.py --agent ./forgeops-agent --backend ws://localhost:18000/api/v1/ws/agent
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location("host_apply", Path(__file__).with_name("host-apply-proof.py"))
assert _spec is not None and _spec.loader is not None
host = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(host)
Failure = host.Failure


def say(message: str) -> None:
    print(f"agent-day: {message}", flush=True)


class Agent:
    """One started agent, with what it says in a file."""

    def __init__(self, arguments: list[str], env: dict[str, str], folder: Path, log: Path) -> None:
        self.log = log
        self._out = log.open("wb")
        self.process = subprocess.Popen(arguments, env=env, cwd=folder, stdin=subprocess.PIPE, stdout=self._out, stderr=self._out)

    def said(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def end(self) -> None:
        """Like a power cut: it is not asked, and cannot tidy up."""
        self.process.kill()
        self.process.wait(timeout=20)
        self._out.close()


def connected(project_id: str, since: str, agent: Agent) -> None:
    until = time.monotonic() + 90
    while time.monotonic() < until:
        device = host.sql(
            "SELECT id FROM agent_devices WHERE status = 'active' AND (session_ended_at IS NULL OR "
            f"session_ended_at < last_seen) AND last_seen > '{since}' AND project_id = '{project_id}'"
        )
        # A computer is active from the pairing on, before it is connected. This is the mark by which the server sends orders.
        mark = ["exec", "-T", "redis", "redis-cli", "exists", f"forgeops:agentsession:{device}"]
        if device and host.run([*host.COMPOSE, *mark]).stdout.strip().endswith("1"):
            return
        if agent.process.poll() is not None:
            break
        time.sleep(1)
    raise Failure(f"the agent did not connect. It said:\n{agent.said()[-3000:]}")


def writes(seeded: dict[str, str], folder: Path) -> None:
    target = folder / "deploy" / "Dockerfile"
    target.unlink(missing_ok=True)
    host.await_status(host.submit(seeded)["change_set_id"], "applied")
    if "FROM node:20-alpine" not in target.read_text(encoding="utf-8"):
        raise Failure(f"{target} does not hold what was approved")


def make_project(folder: Path) -> Path:
    folder.mkdir(parents=True)
    (folder / "package.json").write_bytes(host.UPDATE_OLD.encode())
    (folder / "index.js").write_bytes(b"const express = require('express'); express().listen(3000);")
    return folder


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--backend", default="ws://localhost:18000/api/v1/ws/agent")
    args = parser.parse_args()
    agent = str(Path(args.agent).resolve())
    home = Path(tempfile.mkdtemp(prefix="forgeops-day-")).resolve()
    shop, second = make_project(home / "a user's shop"), make_project(home / "the second one")
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_")} | {"AGENT_STATE_DIR": str(home / "state")}

    def now() -> str:
        return host.sql("SELECT clock_timestamp()")

    seeded, since = host.seed(shop), now()
    command = [agent, "connect", "--code", seeded["code"], "--project", seeded["project_id"]]
    command += ["--backend", args.backend, "--workspace", str(shop), "--replace"]
    running = Agent(command, env, home, home / "1.log")
    try:
        connected(seeded["project_id"], since, running)
        indexed = re.search(r"(\d+) files?", running.said())
        keys = re.search(r"credentials in (\S+)", running.said())
        if indexed is None or int(indexed[1]) < 2:
            raise Failure(f"the files were not sent. It said:\n{running.said()[-3000:]}")
        say(f"connected with one command, {indexed[1]} files sent, keys in: {keys[1] if keys else 'unknown'}")
        writes(seeded, shop)
        say("what was approved is on the disk")

        # Started once more while it runs, as by an impatient double click.
        twice = host.run([agent, "run"], env=env, cwd=home)
        if twice.returncode != 0 or "already" not in twice.stdout:
            raise Failure(f"a second start said: {twice.stdout}{twice.stderr}")
        say("a second start leaves the first one alone")

        running.end()
        since = now()
        running = Agent([agent, "run"], env, home, home / "2.log")
        connected(seeded["project_id"], since, running)
        writes(seeded, shop)
        say("ended the hard way and started again: connected without a new code, and it works")

        since = now()
        copied = host.run([*host.COMPOSE, "cp", "scripts/take_over_host.py", "backend:/tmp/take_over_host.py"])
        moved = host.run(
            [*host.COMPOSE, "exec", "-T", "backend", "python", "/tmp/take_over_host.py", seeded["user_id"], str(second)]
        )
        if copied.returncode != 0 or moved.returncode != 0:
            raise Failure(f"the hand-over failed: {copied.stderr}{moved.stdout[-1500:]}{moved.stderr[-1500:]}")
        # The server writes its log around the answer.
        other = json.loads(next(line for line in moved.stdout.splitlines() if line.startswith('{"project_id"')))
        connected(other["project_id"], since, running)
        (shop / "deploy" / "Dockerfile").unlink()
        writes(other, second)
        if (shop / "deploy" / "Dockerfile").exists():
            raise Failure("it wrote into the folder of the earlier project")
        say("went on with the second project, in its own folder")
        # Something meant for the earlier connection ended the new one a moment later, and nobody was told.
        time.sleep(6)
        writes(other, second)
        say("and it stays connected there")

        bad = re.findall(r"(?i).*(?:unauthenticated|unauthorized|panic|handshake).*", running.said())
        if bad:
            raise Failure("it complained although everything worked:\n" + "\n".join(bad[:5]))

        gone = host.run(
            [*host.COMPOSE, "exec", "-T", "backend", "python", "/tmp/take_over_host.py", "remove", other["user_id"], other["project_id"]]
        )
        if gone.returncode != 0:
            raise Failure(f"it could not be removed: {gone.stdout[-800:]}{gone.stderr[-800:]}")
        try:
            running.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            raise Failure(f"removed in ForgeOps, and it stays open without a connection. It said:\n{running.said()[-1500:]}") from None
        if "was removed in ForgeOps" not in running.said():
            raise Failure(f"it ended without saying why:\n{running.said()[-800:]}")
        say("removed in ForgeOps: it ends and says so")
    finally:
        if running.process.poll() is None:
            running.end()
        host.run([agent, "pair", "--wipe"], env=env)
    say("every step held")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Failure as failure:
        print(f"agent-day FAILED: {failure}", file=sys.stderr, flush=True)
        raise SystemExit(1) from failure
