# SPDX-License-Identifier: Apache-2.0
"""The check that keeps ready-made deployment files out of the product finds them, and finds none."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "check-nothing-is-canned.py"


@pytest.fixture(scope="module")
def check() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_nothing_is_canned", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_product_holds_no_ready_made_file(check: ModuleType) -> None:
    assert check.findings() == []


@pytest.mark.parametrize(
    ("folder", "name", "body"),
    [
        ("backend/src/x", "a.py", 'T = "FROM node:22\\nWORKDIR /app\\nCMD [\\"node\\"]\\n"\n'),
        ("backend/src/x", "b.py", 'def f(n):\n    return f"services:\\n  {n}:\\n    image: nginx\\n"\n'),
        ("backend/src/x", "c.py", 'T = "apiVersion: v1\\nkind: Service\\nmetadata:\\n"\n'),
        ("agent/internal", "d.go", 'package a\n\nconst t = `resource "aws_instance" "a" {\n  ami = "x"\n}\n`\n'),
        ("frontend/features/y", "e.tsx", "export const t = `jobs:\n  a:\n    runs-on: ubuntu\n    steps:\n`;\n"),
    ],
)
def test_one_is_found_wherever_it_hides(check: ModuleType, tmp_path: Path, folder: str, name: str, body: str) -> None:
    (tmp_path / folder).mkdir(parents=True)
    (tmp_path / folder / name).write_text(body, encoding="utf-8")
    assert len(check.findings(tmp_path)) == 1


def test_talking_about_such_a_file_is_not_holding_one(check: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "backend/src").mkdir(parents=True)
    (tmp_path / "backend/src/a.py").write_text(
        '"""FROM scratch\nCOPY a b\nCMD c\n"""\n'
        'SAID = "A Dockerfile starts with FROM.\\nThen it copies files.\\nThen it says what to run."\n'
        'LOOKS_FOR = r"(?m)^FROM\\s+\\S+\\n^COPY x\\n"\n',
        encoding="utf-8",
    )
    assert check.findings(tmp_path) == []
