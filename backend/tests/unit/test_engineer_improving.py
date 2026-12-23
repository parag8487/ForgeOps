# SPDX-License-Identifier: Apache-2.0
"""What the engineer is shown of something that runs, and what becomes of the ideas the user picks."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from src.core.repair_text import attempts_text, repair_situation
from src.core.running_port import Running
from src.engineer.improving import Improvement, changes_of, improvement_problems, running_text


def _running(**more: Any) -> Running:
    defaults: dict[str, Any] = {
        "plan_id": None,
        "environment": "production",
        "kind": "aws",
        "title": "Run it on AWS",
        "status": "applied",
        "since": "2026-12-01 10:00:00+00",
        "files": ("infra",),
        "report": {
            "address": "https://shop.example",
            "estimate": {
                "monthly": 41.51,
                "costs": [{"address": "aws_lb.web", "what": "application load balancer", "dollars": 17.45}],
                "by_use": [{"address": "aws_lb.web", "what": "traffic", "dollars": 0.008, "unit": "LCU and hour"}],
                "not_priced": ["aws_wafv2_web_acl.web"],
            },
        },
        "now": {
            "parts": [
                {
                    "address": "aws_ecs_service.web",
                    "type": "aws_ecs_service",
                    "state": "running 2 of 2",
                    "figures": {"cpu_average": 3.2, "cpu_most": 11.0, "memory_most": 34.4, "something_new": 1},
                }
            ],
            "bill": {
                "months": [{"from": "2026-12-01", "dollars": 29.4, "services": [{"name": "ELB", "dollars": 12.8}]}]
            },
        },
    }
    return Running(**defaults | more)


def test_the_engineer_argues_with_what_was_measured_and_billed() -> None:
    told = running_text(_running())
    for part in (
        "'Run it on AWS' in the environment production, deployed 2026-12-01 10:00, applied.",
        "aws_ecs_service.web (aws_ecs_service): running 2 of 2. In two weeks: processor 3 % on average, 11 % at most, 34 % at most",
        "it costs $41.51 a month before traffic",
        "aws_lb.web: application load balancer, $17.45",
        "$0.008 a LCU and hour",
        "Not in the price: aws_wafv2_web_acl.web.",
        "Really billed from 2026-12-01: $29.40 (ELB $12.80)",
    ):
        assert part in told, part


def test_what_could_not_be_seen_is_said() -> None:
    told = running_text(
        _running(now={"silent": "connection refused", "address": "https://a.example"}, unseen="no agent")
    )
    assert "which does not answer now: connection refused" in told and "could not be seen: no agent" in told
    assert "costs" not in running_text(_running(report={}))


def _idea(**more: Any) -> dict[str, Any]:
    return {
        "id": "smaller",
        "title": "Half the memory",
        "why": "It never used more than a third.",
        "saves_monthly": 3.1,
        "recommended": True,
        "changes": [{"path": "infra/main.tf", "why": "memory = 512 instead of 1024"}],
    } | more


PROJECT: Any = SimpleNamespace(by_path={"secrets.tf": SimpleNamespace(redacted=True)})


@pytest.mark.parametrize(
    ("ideas", "wish", "says"),
    [
        ([], "make it cheaper", "no idea that does it"),
        ([_idea(), _idea()], "", "the id 'smaller' is used twice"),
        ([_idea(changes=[])], "", "needs either `changes`"),
        ([_idea(new_plan=True)], "", "and not both"),
        ([_idea(changes=[{"path": "../x", "why": "something else"}])], "", "'../x' cannot be written"),
        ([_idea(changes=[{"path": "secrets.tf", "why": "something else"}])], "", "holds a secret"),
    ],
)
def test_an_answer_nobody_can_act_on_goes_back(ideas: list[dict[str, Any]], wish: str, says: str) -> None:
    value = Improvement.model_validate({"summary": "What I would do.", "ideas": ideas})
    assert says in " ".join(improvement_problems(value, PROJECT, wish=wish))


def test_to_change_nothing_is_an_answer_when_nobody_asked_for_something() -> None:
    assert improvement_problems(Improvement(summary="Leave it as it is."), PROJECT, wish="") == []
    planned = Improvement.model_validate({"summary": "s", "ideas": [_idea(changes=[], new_plan=True)]})
    assert improvement_problems(planned, PROJECT, wish="move it to Kubernetes") == []


def test_two_ideas_about_one_file_become_one_change() -> None:
    ideas = [
        _idea(),
        _idea(id="logs", changes=[{"path": "infra/main.tf", "why": "keep logs\n for 14 days"}]),
        _idea(id="no"),
    ]
    assert changes_of(ideas, ["logs", "smaller"]) == [
        {"path": "infra/main.tf", "why": "memory = 512 instead of 1024 keep logs for 14 days"}
    ]


def test_the_writer_is_told_that_it_works_and_what_was_chosen() -> None:
    entry = {"kind": "improvement", "ideas": [_idea(), _idea(id="no", title="Another one")], "chosen": ["smaller"]}
    entry["changes"] = changes_of(entry["ideas"], ["smaller"])
    failure = {"cause": "The port was wrong.", "changes": [{"path": "infra/main.tf", "why": "port 3000"}]}
    told = repair_situation([failure, entry])
    assert "This deployment works" in told and "Half the memory" in told and "Another one" not in told
    assert "Believed cause: The port was wrong." in told
    # A later failure is told what was changed at the owner's wish, and not that this had failed to solve anything.
    later = attempts_text([entry])
    assert "ALREADY TRIED" not in later and "memory = 512" in later
