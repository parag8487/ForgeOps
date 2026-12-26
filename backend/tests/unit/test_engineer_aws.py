# SPDX-License-Identifier: Apache-2.0
"""What the engineer is told about the user's AWS: what decides a design, and nothing that is nobody's business."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

from src.core.plan_contract import Answer, Choice, DeliveryStep, Question, Settled
from src.core.plan_store import PlanState
from src.engineer.aws import accounts_text, closed_services, speaks_of_aws
from src.engineer.thinking import Abilities, delivery_text

SEEN: dict[str, Any] = {
    "account": "123456789012",
    "who": "the user sam",
    "region": "eu-central-1",
    "regions": [{"name": "eu-central-1", "place": "Europe (Frankfurt)", "resources": 3}],
    "domains": ["shop.example"],
    "default_vpc": "vpc-1",
    "resources": [
        {"type": "s3:bucket", "name": "assets", "region": "eu-central-1", "arn": "arn:aws:s3:::assets"},
        {"type": "s3:bucket", "name": "logs", "region": "eu-central-1", "arn": "arn:aws:s3:::logs"},
        {"type": "elasticloadbalancing:loadbalancer/app", "name": "shared", "region": "eu-central-1", "arn": "arn:…"},
    ],
    "may_not": ["iam:CreateRole"],
    "prices": [
        {"what": "one public IPv4 address", "unit": "month", "dollars": 3.65},
        {"what": "S3", "unit": "GB and month", "dollars": 0.0245},
    ],
}


def _account(**more: Any) -> Any:
    return SimpleNamespace(**{"name": "The shop", "region": "eu-central-1", "seen": SEEN} | more)


CLOSED = SEEN | {"may_not": ["ec2:CreateSecurityGroup", "ecs:CreateService", "rds:CreateDBInstance"]}


def test_what_an_account_cannot_make_is_named_by_what_people_call_it() -> None:
    closed = closed_services([_account(seen=CLOSED)])
    assert {"ECS", "Fargate", "EC2", "RDS", "EKS"} <= set(closed) and "Lambda" not in closed
    assert closed_services([_account(seen=CLOSED), _account(seen=SEEN | {"may_not": []})]) == (), "the other one can"
    assert closed_services([]) == () and closed_services([_account(seen=None)]) == ()
    told = accounts_text([_account(seen=CLOSED)], {})
    assert "Closed there for now: " in told and "Lambda function with its own address" in told
    assert "Closed there" not in accounts_text([_account(seen=SEEN | {"may_not": []})], {})


def test_a_network_that_could_not_be_read_is_not_taken_for_one_that_is_there() -> None:
    told = accounts_text([_account(seen=SEEN | {"default_vpc": "", "not_allowed": ["networks"]})], {})
    assert "networks could not be read" in told and "default network with" not in told
    assert "networks could not be read" not in accounts_text([_account()], {})


def test_a_design_is_chosen_from_what_is_there_and_what_it_costs_there() -> None:
    told = accounts_text([_account()], {"staging": ("The shop", "eu-west-1")})
    for part in (
        "'The shop', usual region: eu-central-1 (Europe (Frankfurt)).",
        "2 s3:bucket, 1 elasticloadbalancing:loadbalancer/app",
        "load balancer shared in eu-central-1",
        "shop.example",
        "refused: iam:CreateRole",
        "one public IPv4 address $3.65 a month; S3 $0.0245 a GB and month",
        "The environment staging is in eu-west-1 of 'The shop'.",
    ):
        assert part in told, part
    assert "123456789012" not in told and "sam" not in told, "who it is decides nothing"
    assert told in Abilities(aws=told).text()


def test_everything_that_is_there_for_a_module_is_named() -> None:
    """Seen live: a prompt spoke of an image nobody builds, and of values nobody keeps."""

    def told(**settings: Any) -> str:
        step = {"kind": "opentofu", "title": "Make it", "settings": {"directory": "infra", "cloud": "aws", **settings}}
        return delivery_text([DeliveryStep.model_validate(step)])

    image = {"name": "web", "dockerfile": "Dockerfile"}
    full = told(images=[image], environment=["SESSION_SECRET", "TF_VAR_alarm_email"])
    assert "get a value: environment, name, region, secrets_path, image_web, alarm_email. No others do." in full
    assert "In Parameter Store: SESSION_SECRET. " in full
    assert "In Parameter Store: nothing, so nothing is read from there. " in told(images=[image])


def test_a_push_is_not_said_to_deploy_what_forgeops_delivers() -> None:
    """Seen live: an option promised it, and the workflow then had a job that printed a sentence instead."""
    assert "no option says that a push deploys it" in Abilities().text()


def test_an_account_can_be_connected_later() -> None:
    told = accounts_text([], {})
    assert "No account is connected yet" in told and "worked out before anything is made" in told
    assert "not chosen yet" in accounts_text([_account(region=None, seen={})], {})


def _plan(**more: Any) -> PlanState:
    where = Question(
        id="where",
        topic="target",
        ask="Where should it run?",
        why="It decides everything else.",
        kind="one",
        options=[
            Choice(id="here", label="Your own computer", detail="It costs nothing, unlike AWS."),
            Choice(id="fargate", label="A container service", detail="ECS on Fargate, about $35 a month."),
            Choice(id="other", label="Something else"),
        ],
    )
    defaults: dict[str, Any] = {
        "id": uuid.uuid4(),
        "project_id": uuid.uuid4(),
        "questions": [where],
        "answers": {},
        "settled": [],
        "delivery": [],
    }
    return SimpleNamespace(**defaults | more)  # type: ignore[return-value]


def test_aws_is_only_talked_about_when_the_plan_goes_there() -> None:
    assert not speaks_of_aws(_plan())
    assert not speaks_of_aws(_plan(answers={"where": Answer(choice=["other"])}))
    assert not speaks_of_aws(_plan(answers={"where": Answer(choice=["here"])}))
    assert speaks_of_aws(_plan(answers={"where": Answer(choice=["fargate"])}))
    assert speaks_of_aws(_plan(answers={"where": Answer(choice=["other"], text="our AWS account please")}))
    assert speaks_of_aws(_plan(settled=[Settled(topic="target", decision="It stays on EC2, where it is.")]))
    assert not speaks_of_aws(_plan(settled=[Settled(topic="data", decision="The files are in S3 already.")]))
    step = DeliveryStep.model_validate({"kind": "opentofu", "title": "t", "settings": {"cloud": "aws"}})
    assert speaks_of_aws(_plan(delivery=[step]))
