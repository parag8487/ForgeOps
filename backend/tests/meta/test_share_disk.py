# SPDX-License-Identifier: Apache-2.0
"""What the containers see of somebody's computer: its folders, never its keys, and nothing they could change."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.mandatory

REPOSITORY = Path(__file__).resolve().parents[3]


def _script() -> Any:
    spec = importlib.util.spec_from_file_location("share_disk", REPOSITORY / "scripts" / "share-disk.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def disk(tmp_path: Path) -> Path:
    for folder in (".ssh", ".aws", "AppData/Roaming", "Downloads/shop", "my .net things"):
        (tmp_path / "Users" / "me" / folder).mkdir(parents=True)
    (tmp_path / "Users" / "me" / ".git-credentials").write_text("x")
    (tmp_path / "Users" / "me" / "notes.txt").write_text("x")
    (tmp_path / "Users" / "her" / ".kube").mkdir(parents=True)
    (tmp_path / "Windows").mkdir()
    return tmp_path


def _volumes(disk: Path) -> dict[str, list[dict[str, Any]]]:
    said = json.loads(_script().overlay(disk).split("\n", 1)[1])
    return {name: one["volumes"] for name, one in said["services"].items()}


def test_every_home_has_its_private_places_covered(disk: Path) -> None:
    folders, files = _script().private_places(disk)
    assert set(folders) == {"Users/me/.ssh", "Users/me/.aws", "Users/me/AppData", "Users/her/.kube"}
    assert files == ["Users/me/.git-credentials"]


def test_somebody_may_hide_more(disk: Path) -> None:
    folders, _ = _script().private_places(disk, [str(disk / "Users" / "me" / "Downloads" / "shop")])
    assert "Users/me/Downloads/shop" in folders and "Users/me/.ssh" in folders


def test_nothing_is_shared_for_writing(disk: Path) -> None:
    services = _volumes(disk)
    assert set(services) == {"backend", "worker"}
    for volumes in services.values():
        assert volumes[0]["source"] == str(disk), "the disk comes first, or it would lie over what covers it"
        assert all(one["read_only"] is True for one in volumes)
        assert len(volumes) == 1 + 4 + 1


def test_the_installation_itself_shares_no_disk() -> None:
    """Only the script does, because only it covers what is private."""
    import yaml

    for file in ("docker-compose.yml", "docker-compose.e2e.yml"):
        services = yaml.safe_load((REPOSITORY / file).read_text(encoding="utf-8"))["services"]
        for name in ("backend", "backend-agent", "worker"):
            for volume in services.get(name, {}).get("volumes", []):
                assert str(volume).startswith("./") and str(volume).endswith(":ro"), f"{file}, {name}: {volume}"
