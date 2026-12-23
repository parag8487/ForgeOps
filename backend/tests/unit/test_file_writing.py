# SPDX-License-Identifier: Apache-2.0
"""What the writer is told, and how its answer becomes files."""

from __future__ import annotations

from src.core.plan_contract import PlannedFile
from src.core.project_dossier import ProjectFile, build_dossier
from src.generation.writing import split_files, writing_instruction

ANSWER = """Sure.
<<<FILE Dockerfile>>>
FROM node:22
<<<END>>>

<<<FILE docs/how to.md>>>
# Title
```sh
make
```
<<<END>>>
"""


def test_files_come_out_byte_for_byte_whatever_they_contain() -> None:
    files, cut = split_files(ANSWER)
    assert files == {"Dockerfile": "FROM node:22\n", "docs/how to.md": "# Title\n```sh\nmake\n```\n"}
    assert cut is None


def test_a_code_fence_around_one_whole_file_is_not_part_of_it() -> None:
    files, _ = split_files("<<<FILE a.yaml>>>\n```yaml\na: 1\n```\n<<<END>>>\n")
    assert files == {"a.yaml": "a: 1\n"}


def test_a_file_that_was_cut_off_is_named_and_not_delivered() -> None:
    files, cut = split_files("<<<FILE a>>>\nx\n<<<END>>>\n<<<FILE b>>>\nhalf")
    assert files == {"a": "x\n"} and cut == "b"


def test_the_writer_gets_the_prompt_the_project_and_exactly_the_files_that_are_left() -> None:
    dossier = build_dossier(name="shop", files=[ProjectFile("server.js", 5, "h", "listen(4100)")])
    files = [PlannedFile(path=p, purpose="p") for p in ("Dockerfile", "ops/stack.yaml")]
    text = writing_instruction(
        brief="## Goal\nShip.", files=files, wanted=["ops/stack.yaml"], dossier=dossier, budget=50_000,
        done={"Dockerfile": "FROM x\n"}, complaints={"ops/stack.yaml": ["the port is wrong"]}, previous={"ops/stack.yaml": "old: 1\n"},
    )  # fmt: skip
    assert "## Goal\nShip." in text and "listen(4100)" in text
    assert "<<<FILE ops/stack.yaml>>>" in text and "<<<FILE Dockerfile>>>" not in text
    assert "FROM x" in text  # the finished file is shown, so the new one can agree with it
    assert "the port is wrong" in text and "old: 1" in text


def test_a_first_attempt_mentions_no_previous_one() -> None:
    dossier = build_dossier(name="shop", files=[ProjectFile("server.js", 5, "h", "x")])
    text = writing_instruction(
        brief="b", files=[PlannedFile(path="a", purpose="p")], wanted=["a"], dossier=dossier, budget=50_000
    )
    assert "previous" not in text.lower() and "already written" not in text.lower()
