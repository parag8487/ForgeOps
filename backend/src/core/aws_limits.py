# SPDX-License-Identifier: Apache-2.0
"""What AWS refuses an account at this moment, in the words people use, and which parts of a module that concerns.

AWS opens EC2 for a new account hours or days after it was made, and with it networks, containers, load balancers and
databases. The agent asks AWS when it looks at the account, so this is known long before anything is built.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

#: What people call the services that need an action AWS may refuse.
CLOSED_BY: Final[Mapping[str, tuple[str, ...]]] = {
    "ec2:CreateSecurityGroup": ("EC2", "ECS", "Fargate", "EKS", "RDS", "Aurora", "ElastiCache"),
    "ecs:CreateService": ("ECS", "Fargate"),
    "rds:CreateDBInstance": ("RDS", "Aurora"),
    "elasticloadbalancing:CreateLoadBalancer": ("Application Load Balancer",),
    "lambda:CreateFunction": ("Lambda",),
    "cloudfront:CreateDistribution": ("CloudFront",),
}

#: The resources of a module that cannot be made without that action.
_NEEDED_FOR: Final[Mapping[str, re.Pattern[str]]] = {
    "ec2:CreateSecurityGroup": re.compile(
        r"aws_(?:security_group|vpc|subnet|internet_gateway|nat_gateway|eip|route|instance|launch_template|autoscaling_group|"
        r"spot_|ebs_|efs_mount_target|eks_|elasticache_|db_subnet_group)"
    ),
    "ecs:CreateService": re.compile(r"aws_ecs_(?:service|express)"),
    "rds:CreateDBInstance": re.compile(r"aws_(?:db_instance|rds_cluster)"),
    "elasticloadbalancing:CreateLoadBalancer": re.compile(r"aws_(?:lb|alb|elb)(?:$|_listener|_target_group)"),
    "lambda:CreateFunction": re.compile(r"aws_lambda_function$"),
    "cloudfront:CreateDistribution": re.compile(r"aws_cloudfront_distribution"),
}
#: The first thing to call each of them when several are refused at once.
_CALLED: Final[Mapping[str, str]] = {
    "ec2:CreateSecurityGroup": "networks and servers (EC2)",
    "ecs:CreateService": "containers (ECS and Fargate)",
    "rds:CreateDBInstance": "databases (RDS)",
    "elasticloadbalancing:CreateLoadBalancer": "load balancers",
    "lambda:CreateFunction": "functions (Lambda)",
    "cloudfront:CreateDistribution": "CloudFront",
}


def refused_by(seen: Mapping[str, Any] | None) -> list[str]:
    return [str(action) for action in (seen or {}).get("may_not") or []]


def closed_names(refused: Iterable[str]) -> set[str]:
    """The services that cannot be used, by every name they go by."""
    return {name for action in refused for name in CLOSED_BY.get(action, ())}


def closed_services(accounts: Sequence[Any]) -> tuple[str, ...]:
    """What none of the connected accounts can make now, by the names people use. Nothing when no account is connected."""
    closed = [closed_names(refused_by(one.seen)) for one in accounts]
    return tuple(sorted(set.intersection(*closed))) if closed else ()


def refused_for(resource_types: Iterable[str], refused: Iterable[str]) -> list[str]:
    """What a module needs of what is refused, in words. Empty when all of it can be made."""
    wanted = set(resource_types)
    return [
        _CALLED[action]
        for action in refused
        if action in _NEEDED_FOR and any(_NEEDED_FOR[action].match(one) for one in wanted)
    ]


def what_works_instead(refused: Iterable[str]) -> str:
    """Where a project can go on the same day."""
    closed = set(refused)
    in_aws = (
        "a Lambda function with its own address, which works in a new account from the first day and costs nothing while nobody "
        "asks, "
        if "lambda:CreateFunction" not in closed
        else ""
    )
    return f"Choose {in_aws}your own computer with Docker, or Vercel or Cloudflare Pages when it suits the project"
