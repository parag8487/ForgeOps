# SPDX-License-Identifier: Apache-2.0
"""What the setup runs with the Python of somebody's computer has to work on Python 3.10, which Ubuntu 22.04 has. The server itself
runs in its container on a newer one, so nothing else notices. From 2026-10-15 to 2027-01-02 the setup stopped there."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.mandatory

ROOT = Path(__file__).resolve().parents[3]
#: What came with Python 3.11 or later.
NEWER = {
    "datetime": {"UTC"},
    "enum": {"StrEnum", "ReprEnum", "verify"},
    "typing": {"Self", "LiteralString", "assert_never", "Never", "override", "TypeAliasType", "reveal_type", "Unpack"},
    "asyncio": {"TaskGroup", "timeout", "Runner"},
    "contextlib": {"chdir"},
    "itertools": {"batched"},
    "builtins": {"ExceptionGroup"},
}
NEWER_MODULES = {"tomllib", "wsgiref.types"}


def _what_it_loads(file: Path, seen: dict[Path, ast.Module]) -> None:
    """The file, and everything of this repository it imports."""
    if file in seen:
        return
    # A syntax that 3.10 does not know fails right here.
    tree = seen[file] = ast.parse(file.read_text(encoding="utf-8"), str(file), feature_version=(3, 10))
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        base = ROOT / "backend"
        if node.level:
            base = file.parents[node.level - 1]
        parts = (node.module or "").split(".") if node.module else []
        for names in ([*parts], *([*parts, one.name] for one in node.names)):
            for found in (base.joinpath(*names).with_suffix(".py"), base.joinpath(*names, "__init__.py")):
                if names and found.is_file():
                    _what_it_loads(found, seen)


def _run_by_the_setup() -> list[Path]:
    said = (ROOT / "scripts/start-forgeops.sh").read_text(encoding="utf-8")
    return sorted({ROOT / one for one in re.findall(r'"\$LAUNCHER_PY" "\$REPO_ROOT/([\w./-]+\.py)"', said)})


def test_the_setup_runs_what_this_looks_at() -> None:
    assert {one.name for one in _run_by_the_setup()} == {
        "init_ca.py",
        "provision-authentik.py",
        "check-oidc-reachability.py",
    }


@pytest.mark.parametrize("script", _run_by_the_setup(), ids=lambda one: one.name)
def test_it_works_on_python_3_10(script: Path) -> None:
    loaded: dict[Path, ast.Module] = {}
    _what_it_loads(script, loaded)
    wrong = []
    for file, tree in loaded.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and not node.level:
                if node.module in NEWER_MODULES:
                    wrong.append(f"{file.name}: {node.module}")
                wrong += [
                    f"{file.name}: {node.module}.{one.name}"
                    for one in node.names
                    if one.name in NEWER.get(node.module or "", ())
                ]
            elif isinstance(node, ast.Import):
                wrong += [f"{file.name}: {one.name}" for one in node.names if one.name in NEWER_MODULES]
            elif (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.attr in NEWER.get(node.value.id, ())
            ):
                wrong.append(f"{file.name}: {node.value.id}.{node.attr}")
    assert not wrong, f"Python 3.10 does not have {wrong}"
