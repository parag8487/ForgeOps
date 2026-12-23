#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Fail when the product carries a ready-made deployment file.

Every file ForgeOps writes into somebody's project is written for that project, from a prompt its owner has read. This
used to be otherwise: a library of templates stood behind the model, so a run could "succeed" with a file nobody had asked
for and the project had nothing to do with. This keeps such files from coming back, wherever they would hide: a string in
the backend, the agent or the pages that has the shape of a Dockerfile, a Compose file, a manifest, a workflow or a module.

Tests and fixtures are not looked at. They play the user's project and the model's answer, and never ship.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHIPPED = {
    "backend/src": "*.py",
    "agent": "*.go",
    "frontend/app": "*.ts*",
    "frontend/components": "*.ts*",
    "frontend/features": "*.ts*",
    "frontend/lib": "*.ts*",
}
#: Each entry is what a whole file of that kind has, and what a sentence about one does not: two lines of it.
SHAPES: dict[str, tuple[str, str]] = {
    "a Dockerfile": (r"^\s*FROM\s+\S+", r"^\s*(?:RUN|COPY|CMD|ENTRYPOINT|WORKDIR|EXPOSE)\s+\S+"),
    "a Compose file": (r"^\s*services:\s*$", r"^\s+(?:image|build):"),
    "a Kubernetes manifest": (r"^\s*apiVersion:\s*\S+", r"^\s*kind:\s*\S+"),
    "a CI workflow": (r"^\s*runs-on:\s*\S+", r"^\s*(?:-\s+)?(?:steps|uses|run):"),
    "an infrastructure module": (r"^\s*(?:resource|provider|terraform|module)\b[^\n]*\{\s*$", r"^\s*\w+\s*=\s*\S+"),
}
_SKIP = re.compile(
    r"(?:^|/)(?:node_modules|\.next|testdata|__tests__|e2e|dist)/|_test\.go$|\.(?:test|spec)\.tsx?$|\.d\.ts$"
)
_GO_STRING = re.compile(r"`([^`]*)`")
_TS_STRING = re.compile(r"`((?:\\.|[^`\\])*)`")


def _python_strings(source: str) -> Iterator[tuple[int, str]]:
    tree = ast.parse(source)
    described = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in described:
            yield node.lineno, node.value
        elif isinstance(node, ast.JoinedStr):
            parts = (p.value if isinstance(p, ast.Constant) and isinstance(p.value, str) else "X" for p in node.values)
            yield node.lineno, "".join(parts)


def _strings(path: Path) -> Iterator[tuple[int, str]]:
    source = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        yield from _python_strings(source)
        return
    for found in (_GO_STRING if path.suffix == ".go" else _TS_STRING).finditer(source):
        yield source.count("\n", 0, found.start()) + 1, found.group(1)


def shape_of(body: str) -> str | None:
    """What ready-made file `body` is, or None. A regular expression that looks for such a file is not one."""
    if body.count("\n") < 2 or "(?" in body:
        return None
    for name, patterns in SHAPES.items():
        if all(re.search(pattern, body, re.M) for pattern in patterns):
            return name
    return None


def findings(root: Path = ROOT) -> list[str]:
    found: set[str] = set()
    for folder, pattern in SHIPPED.items():
        for path in sorted((root / folder).rglob(pattern)):
            name = path.relative_to(root).as_posix()
            if _SKIP.search(name):
                continue
            for line, body in _strings(path):
                if (shape := shape_of(body)) is not None:
                    found.add(f"{name}:{line}: holds {shape}")
    return sorted(found)


def main() -> int:
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    if found := findings():
        print("The product carries ready-made deployment files:\n")
        print("\n".join(f"  {line}" for line in found))
        print("\nWhat a project needs is written for it by the engineer, from the plan its owner approved.")
        return 1
    print("No ready-made deployment file in the product.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
