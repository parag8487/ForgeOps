# SPDX-License-Identifier: Apache-2.0
"""The number beside the written files is the number the next scan will show."""

from __future__ import annotations

from src.core.score_change import score_change

from .test_content_regression import COMPLIANT, DEGRADED, PATH


def _change(files: dict[str, str], project: dict[str, str]):
    return score_change(files, paths=list(project), bodies=project)


def test_a_worse_file_lowers_the_score_and_the_checks_that_fall_are_named() -> None:
    change = _change({PATH: DEGRADED}, {PATH: COMPLIANT})
    assert change.after < change.before
    lost = {check: (before, after) for check, before, after in change.lost}
    assert lost["kubernetes_probes_declared"][1] == 0 and lost["kubernetes_resource_limits_declared"][1] == 0
    assert change.gained == ()


def test_a_better_file_raises_it_by_exactly_as_much() -> None:
    down, up = _change({PATH: DEGRADED}, {PATH: COMPLIANT}), _change({PATH: COMPLIANT}, {PATH: DEGRADED})
    assert (up.before, up.after) == (down.after, down.before)
    assert {c for c, _, _ in up.gained} == {c for c, _, _ in down.lost}


def test_writing_what_is_there_already_changes_nothing() -> None:
    change = _change({PATH: COMPLIANT}, {PATH: COMPLIANT})
    assert change.before == change.after and change.gained == change.lost == ()


def test_a_new_file_counts_for_a_project_that_has_none_and_the_result_can_be_sent_to_a_page() -> None:
    change = _change(
        {"Dockerfile": 'FROM python:3.13.1-slim\nUSER 10001\nCMD ["python", "main.py"]\n'}, {"main.py": "print(1)\n"}
    )
    assert change.after > change.before
    assert "dockerfile_present" in {row["id"] for row in change.as_dict()["gained"]}  # type: ignore[index]
