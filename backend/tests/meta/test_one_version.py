# SPDX-License-Identifier: Apache-2.0
"""One number for everything. The application said 2.4.0 for months while its releases were called v0.2.x, and nobody who reported
a fault could say which one they had."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest
from src.core.config import Settings

pytestmark = pytest.mark.mandatory

ROOT = Path(__file__).resolve().parents[3]


def _said(file: str, pattern: str) -> str:
    found = re.findall(pattern, (ROOT / file).read_text(encoding="utf-8"), re.M)
    assert len(found) == 1, f"{file} says it {len(found)} times"
    return str(found[0])


def test_every_place_says_the_same_version() -> None:
    said = {
        "the setup for Windows": _said("scripts/start-forgeops.ps1", r"^\$IntendedVersion = 'v([\d.]+)'"),
        "the setup for Linux and macOS": _said("scripts/start-forgeops.sh", r'^INTENDED_VERSION="v([\d.]+)"'),
        "the server": str(Settings.model_fields["service_version"].default),
        "the agent the page offers": str(Settings.model_fields["agent_release_tag"].default).removeprefix("v"),
        "the package of the server": tomllib.loads((ROOT / "backend/pyproject.toml").read_text(encoding="utf-8"))[
            "project"
        ]["version"],
        "the website": json.loads((ROOT / "frontend/package.json").read_text(encoding="utf-8"))["version"],
        "SERVICE_VERSION of .env.example": _said(".env.example", r"^SERVICE_VERSION=([\d.]+)"),
        "AGENT_RELEASE_TAG of .env.example": _said(".env.example", r"^AGENT_RELEASE_TAG=v([\d.]+)"),
        "the README": _said("README.md", r"The published agent is `v([\d.]+)`"),
        "the guide for the agent": _said(
            "docs/connecting-an-agent.md", r"`AGENT_RELEASE_TAG`, `v([\d.]+)` at the moment"
        ),
    }
    assert len(set(said.values())) == 1, said
