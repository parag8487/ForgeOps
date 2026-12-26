# SPDX-License-Identifier: Apache-2.0
"""What a senior engineer knows about AWS before anybody asks: what is in the account, what things cost there, and how the
same result is had for less.

The prices are the ones AWS charges in the region of the connected account. The agent reads them from AWS's price list, so
a design is chosen by its bill and not by what a model remembers of one.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, Final

from ..core.aws_module import goes_to_aws
from ..core.plan_store import PlanState

#: Words that say that a project goes to AWS.
_AWS: Final = re.compile(
    r"\b(?:AWS|Amazon|ECS|Fargate|EKS|EC2|S3|CloudFront|Lambda|RDS|Aurora|DynamoDB|SageMaker|Bedrock)\b"
)
#: A place that is not in a cloud, however much its description compares it with one.
_HERE: Final = re.compile(r"\b(?:own|this|your|my|local) (?:computer|machine|laptop|server)\b|\blocal", re.I)
#: What is worth knowing by name, because another project can share it instead of paying for its own.
_SHARED: Final = {
    "elasticloadbalancing:loadbalancer/app": "load balancer",
    "ecs:cluster": "container cluster",
    "eks:cluster": "Kubernetes cluster",
    "rds:db": "database",
    "rds:cluster": "database cluster",
    "elasticache:cluster": "cache",
    "ec2:natgateway": "NAT gateway",
    "cloudfront:distribution": "CloudFront distribution",
}

CHOOSING: Final = """## CHOOSING ON AWS

Your job is the same result for less money, without a surprise on the bill. Work a design out from the prices, say what an option costs in a month with little traffic, and say what makes it grow. When two designs are close, take the one with less to look after.

What fits what:
- Nothing runs (a static site, a single-page application): the files in a private S3 bucket behind CloudFront. Cents a month, with HTTPS. An API that belongs to it is reached through the same CloudFront address under a path such as /api/*, so no address is built into the site and the browser needs no permission for another origin.
- Asked rarely or in bursts, answers within seconds, keeps nothing in memory, holds no connection open: a Lambda function made from the same container image. With the Lambda Web Adapter an ordinary web server needs no change. It costs nothing while nobody asks. It has an https address of its own, an `aws_lambda_function_url`, and needs CloudFront in front only for a domain or for files that are kept close to the visitors. An address that is open to everybody has `authorization_type = "NONE"` and two `aws_lambda_permission` for the principal "*": one for `lambda:InvokeFunctionUrl` with `function_url_auth_type = "NONE"`, and one for `lambda:InvokeFunction` with `invoked_via_function_url = true`. A value from Parameter Store does not reach a function by itself, so an application that needs secrets and cannot read them itself belongs on ECS.
- Runs all the time, holds connections open, or works in the background: ECS on Fargate, on ARM unless something it depends on has no ARM build. Start with the smallest size the code can live in and scale by the number of copies. Reached through an Application Load Balancer.
- Several small parts for one team, a demo, a side project: the same ECS services on one small virtual machine in an auto scaling group cost less than a Fargate task for each of them.
- Work from a queue: an ECS service without a load balancer, scaled by the length of the queue, and on Fargate Spot when a piece of work may be started twice. Work by the clock: EventBridge Scheduler starts a task or a function; nothing runs in order to wait.
- PostgreSQL and MySQL: RDS or Aurora, never a container. Aurora Serverless v2 with a minimum of 0 pauses while nobody uses it and needs about 15 seconds to wake up, which suits development and rare use. For something that is used every day a small RDS instance costs less. Two zones only where an hour without it is worse than paying double.
- Files that users upload: S3, never the disk of a container.
- An application that keeps its data in files of its own: one copy with an EFS volume, and nothing else in it has to change. The volume has an access point for the user the container runs as, `transit_encryption = "ENABLED"`, and lets in port 2049 from the tasks only. The service has `depends_on` on the mount targets, and `deployment_maximum_percent = 100` with `deployment_minimum_healthy_percent = 0`, so that two versions never write at the same time. Backups are an `aws_efs_backup_policy` of its own.
- A cache: a container beside the application when it may forget everything, ElastiCache when several copies share it.
- A model: on the processor first, which is often enough. A GPU costs hundreds of dollars a month while it waits, so it exists only while there is work: an auto scaling group that starts at zero, spot instances where work can be repeated, or asynchronous inference in SageMaker. The weights come from S3 or are in the image.
- Kubernetes (EKS): when the project has manifests already or the user asks for it. Its control plane alone costs more than most small applications.

What a new account cannot do yet:
- AWS activates EC2, and with it networks, containers, load balancers and databases, some time after an account was opened. CloudFront wants the account verified by AWS Support first. S3, Lambda and DynamoDB work from the first minute, so a function with its own address is what can run there on the first day.

What nobody expects on a bill:
- A NAT gateway costs more than the application behind it. Tasks go into public subnets with a public address and a security group that lets in the load balancer and nothing else. Databases go into subnets without a way out.
- Every public IPv4 address is paid for, and a load balancer has one in each subnet, so it gets two subnets.
- One load balancer can serve several projects by host name. If the account has one that fits, offer to share it.
- Logs are kept for ever unless `retention_in_days` says otherwise. Two weeks are enough for most.
- Secrets Manager charges for each secret. Parameter Store does not, and ForgeOps uses it.
- Traffic that leaves AWS is paid for. Through CloudFront the first terabyte of a month is free.
- Everything twice in a staging environment.

What has to be right however small it is:
- One module serves every environment. What differs hangs on `var.environment`: the number of copies, the size, two zones.
- Each part has a role of its own that may do only what its code does. Nothing that is stored is public or unencrypted, and a database lets in only the application's security group.
- Data outlives the deployment: automated backups, and a final snapshot with a name that is new every time.
- A new version replaces the old one without a gap: `deployment_circuit_breaker` with rollback, a health check on a path that exists, a `deregistration_delay` of 30 seconds, `skip_destroy = true` on the task definition.
- A migration runs before the new version, once: a container of the same task that is not essential and that the application waits for with `dependsOn` and `SUCCESS`.
- Automatic scaling follows a target, such as 60 percent of the processor, and has a maximum. The maximum is also the maximum of the bill.
- Somebody is told when it breaks: alarms for errors, for targets that do not answer and for a disk that fills up, to an address the user gives.
- HTTPS always. When the zone of the domain is in the account, the certificate is made and confirmed by the module. Without a domain CloudFront in front of it has an HTTPS address for nothing."""


def speaks_of_aws(plan: PlanState, *more: str) -> bool:
    """Whether AWS is where this plan goes, as far as it has been decided."""
    if any(goes_to_aws(step) for step in plan.delivery):
        return True
    chosen = []
    for question in plan.questions:
        if (answer := plan.answers.get(question.id)) is None:
            continue
        labels = {
            o.id: f"{o.label} {o.detail}" if question.topic == "target" and not _HERE.search(o.label) else o.label
            for o in question.options
        }
        chosen += [labels.get(choice, "") for choice in answer.choice] + [answer.text]
    return bool(_AWS.search(" ".join([*chosen, *(s.decision for s in plan.settled if s.topic == "target"), *more])))


def accounts_text(accounts: Sequence[Any], places: Mapping[str, tuple[str, str]]) -> str:
    """The connected accounts as far as they matter for a plan. Their numbers and who signed in are nobody's business."""
    lines = ["## THE USER'S AWS", ""]
    if not accounts:
        return "\n".join(
            [
                *lines,
                "No account is connected yet. That is no obstacle: on the page the user connects one when the plan needs it, by "
                "signing in to AWS in the browser, with a login that is on the computer already, or with an access key. Prices "
                "differ between regions, so call yours rough ones. The exact ones are worked out before anything is made.",
            ]
        )
    for one in accounts:
        seen = one.seen or {}
        regions = {r.get("name"): r for r in seen.get("regions") or []}
        region = one.region or seen.get("suggested") or ""
        where = (
            f"{region} ({regions[region]['place']})"
            if regions.get(region, {}).get("place")
            else region or "not chosen yet"
        )
        lines.append(f"- '{one.name}', usual region: {where}.")
        resources = [r for r in seen.get("resources") or [] if isinstance(r, Mapping)]
        if resources:
            counted = Counter(str(r.get("type")) for r in resources).most_common(12)
            lines.append(f"  In it: {', '.join(f'{number} {kind}' for kind, number in counted)}.")
            named = [
                f"{_SHARED[str(r.get('type'))]} {r.get('name')} in {r.get('region')}"
                for r in resources
                if str(r.get("type")) in _SHARED
            ][:20]
            if named:
                lines.append(f"  By name: {'; '.join(named)}.")
        if domains := seen.get("domains"):
            lines.append(f"  Domains whose zone is in it: {', '.join(domains)}.")
        if seen.get("default_vpc"):
            lines.append("  It has a default network with public subnets.")
        if may_not := seen.get("may_not"):
            lines.append(
                f"  This login is refused: {', '.join(may_not)}. A design that needs one of these cannot be made."
            )
        if closed := closed_services([one]):
            lines.append(
                f"  Closed there for now: {', '.join(closed)}. Do not recommend them. An option that uses one says that it has "
                "to wait until AWS allows it."
                + (
                    ""
                    if "Lambda" in closed or "ECS" not in closed
                    else " What answers requests and keeps nothing can run there today as a Lambda function with its own "
                    "address, so offer that when it fits."
                )
            )
        if "networks" in (seen.get("not_allowed") or []):
            lines.append("  Its networks could not be read, so do not count on there being one. Say so to the user.")
        if prices := seen.get("prices"):
            listed = "; ".join(f"{p['what']} {_dollars(float(p['dollars']))} a {p['unit']}" for p in prices)
            lines.append(f"  Prices in {seen.get('region') or region} from AWS's price list, in US dollars: {listed}.")
    lines += [f"- The environment {name} is in {region} of '{account}'." for name, (account, region) in places.items()]
    lines += ["", "The user chooses the account and the region for an environment on the page. Do not ask for them."]
    return "\n".join(lines)


#: What people call the services that need an action AWS may refuse.
_CLOSED_BY: Final[Mapping[str, tuple[str, ...]]] = {
    "ec2:CreateSecurityGroup": ("EC2", "ECS", "Fargate", "EKS", "RDS", "Aurora", "ElastiCache"),
    "ecs:CreateService": ("ECS", "Fargate"),
    "rds:CreateDBInstance": ("RDS", "Aurora"),
    "lambda:CreateFunction": ("Lambda",),
    "cloudfront:CreateDistribution": ("CloudFront",),
}


def closed_services(accounts: Sequence[Any]) -> tuple[str, ...]:
    """What none of the connected accounts can make now, by the names people use. Nothing when no account is connected."""
    closed = [
        {name for action in (one.seen or {}).get("may_not") or [] for name in _CLOSED_BY.get(action, ())}
        for one in accounts
    ]
    return tuple(sorted(set.intersection(*closed))) if closed else ()


def _dollars(amount: float) -> str:
    return f"${amount:.2f}" if amount >= 0.1 else f"${amount:.4f}"
