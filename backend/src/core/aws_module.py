# SPDX-License-Identifier: Apache-2.0
"""An OpenTofu module for AWS: what ForgeOps does around it, and what a file has to be like for that to work.

The engineer plans with `HOW_IT_IS_DONE`, the writer writes with it, and `module_problems` looks whether the result keeps to
it. Most of what is looked for here AWS would refuse as well, but only after half of the module had been made.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from .plan_contract import DeliveryStep

#: The variables ForgeOps fills in for every module. The rest are for modules that go to AWS, with one `image_…` for each image.
GIVEN: Final = frozenset({"name", "environment"})
GIVEN_IN_AWS: Final = GIVEN | {"region", "secrets_path"}

HOW_IT_IS_DONE: Final = """## HOW FORGEOPS CARRIES OUT A MODULE FOR AWS

Everything the project needs in AWS is one OpenTofu module, delivered by one step of the kind `opentofu` with `settings.cloud` = "aws" and `settings.directory`. ForgeOps does the rest, so the module leaves it out:
- The user chooses the account and the region on the page. `provider "aws" {}` names no region, no profile and no key. A second provider with an `alias` and region us-east-1 is there only when CloudFront needs a certificate or a firewall.
- `terraform { backend "s3" {} }` stays empty. ForgeOps keeps the state in a private bucket of that account, which it makes itself. OpenTofu 1.12 and version 6 of the provider `hashicorp/aws` carry the module out.
- ForgeOps fills in the variables `name` (the project), `environment`, `region`, `secrets_path`, and one `image_<name>` for each image of `settings.images`. The module declares those it uses, without a default. Everything is named after `${var.name}-${var.environment}`, because several environments may share an account; the name of a load balancer or a target group is cut to 32 characters and does not end in a hyphen. The names of S3 buckets are shared by everybody who uses AWS, so a bucket gets `bucket_prefix = "${var.name}-${var.environment}-"` and no `bucket`.
- Images: ForgeOps builds each image of `settings.images`, which has a short `name`, its `dockerfile`, its `context` and the `platform` it runs on, and sends it to the registry of the account. The finished address is in `var.image_<name>`. The module makes no ECR repository. When it runs on another processor than the computer that builds it has, everything a stage does is emulated and many times slower: a stage that compiles or bundles starts with `FROM --platform=$BUILDPLATFORM` and builds for `$TARGETOS` and `$TARGETARCH`, and only the last stage is of the processor it runs on.
- A web server as a Lambda function: it stays the program it is, on its ordinary base image and not on one of Lambda's, which start a handler and no server. The last stage has the Lambda Web Adapter as well, `COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.0.1 /lambda-adapter /opt/extensions/lambda-adapter`, which hands each request on to the server. The function is told `AWS_LWA_PORT`, the port the server listens on, and `AWS_LWA_READINESS_CHECK_PATH`, a path that answers as soon as it has started. Only /tmp can be written to. It has a `timeout` of 30 seconds or more and a `memory_size` of 512 or more, because the defaults of 3 seconds and 128 MB are too little to start a server, and its log group `/aws/lambda/<name of the function>` is in the module.
- Values: ForgeOps keeps every name of `settings.environment` encrypted in Parameter Store as `${var.secrets_path}/NAME`, before anything is made, and starts whatever reads one again when it changes. A container gets it with `secrets = [{ name = "NAME", valueFrom = "arn:aws:ssm:…:parameter${var.secrets_path}/NAME" }]`, and its execution role may `ssm:GetParameters` on that path. Nothing else is there: what is no secret, such as a port or a directory, is written in the module as plain `environment`, or left out where the code has the right default. A value is never a variable or a data source of the module, because those are written into the state. Only what the module itself needs, such as an e-mail address for alarms, is `TF_VAR_name` in `settings.environment` and a variable `name`.
- A password the module needs for its own database is made without being written into the state either: `ephemeral "random_password"`, given to the database as `password_wo` and, inside the finished address, to an `aws_ssm_parameter` at `${var.secrets_path}/DATABASE_URL` as `value_wo`, each with its `…_wo_version`. The parameter has `lifecycle { replace_triggered_by = [the database] }`. Such a value is only sent again when its version is raised. Whoever changes the address raises the version of the address and that of the password together, because the random password is another one each time. Nobody is asked for such a value, so it is not in `settings.environment`.
- PostgreSQL 15 and newer in RDS, and 17 and newer in Aurora, refuse a connection that is not encrypted. The address says so in the words of the project's driver: `?sslmode=require` for most, `?sslmode=no-verify` for node-postgres (`pg`), which would otherwise look for AWS's certificate in the image, and `?ssl=require` for asyncpg.
- Websites, and nothing else: `settings.sites` says where the finished files are, a directory of the project or a `path` in an image that builds them, and which outputs of the module name the `bucket` and the `distribution`. ForgeOps sends the files after the module is applied, with the right caching, and clears CloudFront. The module makes the bucket and the distribution and no `aws_s3_object`.
- One output is `url`, the address ForgeOps asks afterwards, with https:// where there is HTTPS.
- The user is shown everything that would be created, changed and deleted, and what it costs, before it is made. Afterwards ForgeOps watches services, functions, databases and distributions until they work, and reads their logs when they do not. So the module never waits (`wait_for_steady_state`), and it starts no program: no `provisioner`, no `null_resource`, no `external` data source.
- A pipeline beside it tests the project and builds the image to see that it can be built. It signs in nowhere, pushes nothing and never applies the module: ForgeOps builds and sends the images with every deployment, and two that change the same things undo each other's work. It has no job for the delivery, not even one that says so.
- A new version is another image and another plan of the same module, so there is no `ignore_changes` on an image or a task definition. Where automatic scaling sets the number of copies, `ignore_changes = [desired_count]` belongs to the service.
- Taking everything down has to work. A bucket has `force_destroy` only when its contents can be made again. There is no `prevent_destroy`, and `deletion_protection` only when the user asked for it: ForgeOps shows what will be deleted and asks twice."""

_HEAD: Final = re.compile(
    r'^[ \t]*(?P<kind>resource|data|ephemeral|provider|variable|output|terraform|module|locals|backend|provisioner)\b[ \t]*(?:"(?P<one>[^"]*)")?[ \t]*(?:"(?P<two>[^"]*)")?[ \t]*\{',
    re.M,
)
_NOT_A_NAME: Final = re.compile(r"[^a-z0-9_]+")
#: Words in the name of a value that somebody has to type and that nobody else may read. An address often holds a password.
_MAY_BE_SECRET: Final = re.compile(
    r"key|secret|token|passw|pwd|credential|auth|private|cert|salt|pepper|webhook|dsn|url|uri|connection", re.I
)
#: What Fargate offers, in MiB for each number of CPU units: the least, the most, and the step between them.
_FARGATE: Final[dict[int, tuple[int, int, int]]] = {
    256: (512, 2048, 512),
    512: (1024, 4096, 1024),
    1024: (2048, 8192, 1024),
    2048: (4096, 16384, 1024),
    4096: (8192, 30720, 1024),
    8192: (16384, 61440, 4096),
    16384: (32768, 122880, 8192),
}


@dataclass(frozen=True, slots=True)
class Block:
    """One block of a module, such as `resource "aws_lb" "web"`, with everything between its braces."""

    path: str
    kind: str
    type: str
    name: str
    body: str

    def value(self, setting: str) -> str | None:
        """What a setting of the block itself is set to, as it is written. One of a block inside it is not meant."""
        for found in re.finditer(rf"^[ \t]*{re.escape(setting)}[ \t]*=[ \t]*(.+?)[ \t]*$", self.body, re.M):
            before = self.body[: found.start()]
            if all(before.count(left) == before.count(right) for left, right in ("{}", "()", "[]")):
                value = found[1]
                for line in self.body[found.end() :].splitlines()[1:]:  # a list may stand on several lines
                    if value.count("[") <= value.count("]"):
                        break
                    value += f" {line.strip()}"
                return value
        return None


def goes_to_aws(step: DeliveryStep) -> bool:
    return step.kind == "opentofu" and step.settings.cloud == "aws"


def image_variables(module: Sequence[Block]) -> list[str]:
    """The variables that wait for the address of an image."""
    waiting = (one for one in module if one.kind == "variable" and one.type.startswith("image_"))
    return sorted({one.type for one in waiting if one.value("default") is None})


def image_variable(name: str) -> str:
    """The module's variable for an image. The same rule as `imageVariable` in the agent."""
    return "image_" + _NOT_A_NAME.sub("_", name.lower())


def files_of(step: DeliveryStep, bodies: Mapping[str, str]) -> dict[str, str]:
    """The files OpenTofu reads for a step: every `.tf` in its directory and none below it."""
    folder = (step.settings.directory or ".").strip("./")
    return {
        path: body
        for path, body in bodies.items()
        if path.endswith(".tf") and path.rpartition("/")[0].strip("./") == folder
    }


def without_comments(source: str) -> str:
    """The same text with its comments blanked out. A `#` or `//` inside quotes is part of a value."""
    kept, at, quoted = [], 0, False
    while at < len(source):
        char, pair = source[at], source[at : at + 2]
        if quoted:
            kept += [pair] if char == "\\" else [char]
            at += 2 if char == "\\" else 1
            quoted = char != '"' and char != "\n"
        elif char == "#" or pair == "//":
            end = source.find("\n", at)
            at = len(source) if end < 0 else end
        elif pair == "/*":
            end = source.find("*/", at)
            at = len(source) if end < 0 else end + 2
        else:
            quoted = char == '"'
            kept += [char]
            at += 1
    return "".join(kept)


def blocks(path: str, source: str) -> Iterator[Block]:
    """Every block of a file, and those inside `terraform` and inside resources as well."""
    code = without_comments(source)
    for head in _HEAD.finditer(code):
        yield Block(path, head["kind"], head["one"] or "", head["two"] or "", enclosed(code, head.end()))


def enclosed(text: str, start: int) -> str:
    """What stands between the brace that ends at `start` and the one that closes it."""
    depth = 1
    for index in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[index], 0)
        if depth == 0:
            return text[start:index]
    return text[start:]


def made_parameters(module: Sequence[Block]) -> set[str]:
    """The values the module puts into Parameter Store itself, such as the address of a database it makes."""
    found = set()
    for one in module:
        if one.kind == "resource" and one.type == "aws_ssm_parameter":
            name = re.search(r"\$\{var\.secrets_path\}/([A-Za-z_]\w*)", one.value("name") or "")
            found |= {name[1]} if name else set()
    return found


def read_parameters(module: Sequence[Block]) -> set[str]:
    """The values something in the module reads from Parameter Store by name."""
    return {
        name
        for one in module
        if one.kind == "resource" and one.type != "aws_ssm_parameter" or one.kind in {"data", "locals"}
        for name in re.findall(r"\$\{var\.secrets_path\}/([A-Za-z_]\w*)", one.body)
    }


def platform_of(module: Sequence[Block]) -> str:
    """What the images of a module have to be built for. AWS runs x86 unless something else is written there."""
    body = "\n".join(one.body for one in module)
    return "linux/arm64" if re.search(r'"(?:ARM64|arm64)"', body) else "linux/amd64"


def module_problems(
    step: DeliveryStep, bodies: Mapping[str, str], *, before: Mapping[str, str] | None = None
) -> list[tuple[str, str, bool]]:
    """What would not work, as the file to change, a sentence, and whether it stops the deployment. `before` is what the
    project has now, which may run already."""
    files = files_of(step, bodies)
    if not goes_to_aws(step) or not files:
        return []
    module = [one for path, body in files.items() for one in blocks(path, body)]
    first = next((one.path for one in module if one.kind == "terraform"), next(iter(files)))
    return [
        *_about_forgeops(step, module, first),
        *_about_values(step, module, first, files),
        *_about_aws(module, first),
        *_about_functions(module),
        *_about_kept_files(module),
        *_about_data(module),
        *_about_secrets_sent_again(
            module, [one for path, body in files_of(step, before or {}).items() for one in blocks(path, body)]
        ),
    ]


def _about_forgeops(step: DeliveryStep, module: Sequence[Block], first: str) -> Iterator[tuple[str, str, bool]]:
    backends = [one for one in module if one.kind == "backend"]
    if not any(one.type == "s3" for one in backends):
        yield (
            first,
            'its `terraform` block has no `backend "s3" {}`, so nobody would remember what it has made, and nothing of it '
            "could ever be changed or removed",
            True,
        )
    for one in backends:
        if one.type != "s3" or one.body.strip():
            yield (
                one.path,
                'ForgeOps fills in where the state is kept, so write `backend "s3" {}` with nothing in it',
                True,
            )
    for one in module:
        if one.kind == "provider" and one.type == "aws":
            for setting in ("profile", "access_key", "secret_key", "shared_credentials_files"):
                if one.value(setting) is not None:
                    yield one.path, f'`provider "aws"` sets `{setting}`. ForgeOps signs in, so leave it out', True
            region = one.value("region")
            if region is not None and one.value("alias") is None and region != "var.region":
                yield (
                    one.path,
                    f'`provider "aws"` is fixed to {region}. The user chooses the region, so leave it out',
                    True,
                )
        if one.kind == "provisioner" or one.type in {"null_resource", "external"}:
            yield (
                one.path,
                f"`{one.type}` runs a program on the user's computer, which ForgeOps does not do. Do it with a resource, or in "
                "the image",
                True,
            )
        if (one.value("wait_for_steady_state") or "") == "true":
            yield (
                one.path,
                f"`{one.type}.{one.name}` waits with `wait_for_steady_state`. ForgeOps watches it, and says why when it does "
                "not start. Leave it out",
                True,
            )
        if one.type == "aws_ecr_repository":
            yield one.path, "it makes a registry, and ForgeOps keeps the images in one of its own. Leave it out", False
    outputs = {one.type for one in module if one.kind == "output"}
    for site in step.settings.sites:
        for output in filter(None, (site.bucket, site.distribution)):
            if output not in outputs:
                yield (
                    first,
                    f'the website is sent to what the output "{output}" says, and there is no such output',
                    True,
                )
    if not outputs:
        yield first, "no output says where it can be reached, so ForgeOps cannot look whether it answers", False


def _about_values(
    step: DeliveryStep, module: Sequence[Block], first: str, files: Mapping[str, str]
) -> Iterator[tuple[str, str, bool]]:
    declared = {one.type for one in module if one.kind == "variable"}
    for image in step.settings.images:
        if (variable := image_variable(image.name)) not in declared:
            yield (
                first,
                f'the image "{image.name}" is built for it, and it has no variable "{variable}" to take its address',
                True,
            )
    built = {image_variable(image.name) for image in step.settings.images}
    for variable in image_variables(module):
        if variable not in built:
            yield (
                first,
                f'the variable "{variable}" waits for the address of an image, and none is built for it. ForgeOps builds '
                f"{', '.join(sorted(built)) or 'none for this module'}",
                True,
            )
    for name in sorted(read_parameters(module) - made_parameters(module) - set(step.settings.environment)):
        if not _MAY_BE_SECRET.search(name):
            yield (
                first,
                f"{name} is read from Parameter Store, where nobody puts it, because it is no secret. Write its value in the "
                "module as plain `environment`, or leave it out where the code has the right default",
                True,
            )
    everything = "\n".join(files.values())
    for name in step.settings.environment:
        if not name.startswith("TF_VAR_") and not re.search(rf"\b{re.escape(name)}\b", everything):
            yield first, f"{name} is kept at `${{var.secrets_path}}/{name}`, and nothing in the module reads it", True


def _about_aws(module: Sequence[Block], first: str) -> Iterator[tuple[str, str, bool]]:
    for one in module:
        if one.type == "aws_ecs_task_definition" and '"FARGATE"' in one.body:
            cpu, memory = _number(one.value("cpu")), _number(one.value("memory"))
            if cpu is not None and cpu < max(_FARGATE) and cpu not in _FARGATE:
                yield one.path, f"Fargate has no {cpu} CPU units, only {', '.join(map(str, _FARGATE))}", True
            elif cpu in _FARGATE and memory is not None:
                least, most, step = _FARGATE[cpu]
                if not least <= memory <= most or (memory - least) % step:
                    yield (
                        one.path,
                        f"Fargate has no {memory} MiB with {cpu} CPU units, only {least} to {most} in steps of {step}",
                        True,
                    )
        if one.type == "aws_cloudwatch_log_group" and one.kind == "resource" and one.value("retention_in_days") is None:
            yield one.path, f"`{one.type}.{one.name}` keeps every line for ever, and that is paid for", False
        if one.kind == "data" and one.type == "aws_ssm_parameter" and "var.secrets_path" in one.body:
            yield (
                one.path,
                f"`data.{one.type}.{one.name}` writes the value it reads into the state. Let what needs it read it when it "
                "starts",
                False,
            )
        if one.type == "aws_nat_gateway":
            yield (
                one.path,
                "a NAT gateway costs more every month than a small application. Tasks with a public address and a closed "
                "security group do not need one",
                False,
            )


def _about_functions(module: Sequence[Block]) -> Iterator[tuple[str, str, bool]]:
    invoking = [one for one in module if one.type == "aws_lambda_permission" and 'lambda:InvokeFunction"' in one.body]
    for one in module:
        if one.type == "aws_lambda_function_url" and '"NONE"' in (one.value("authorization_type") or ""):
            if not invoking:
                yield (
                    one.path,
                    f"every visitor of `{one.type}.{one.name}` would get a 403: an open address needs a second "
                    '`aws_lambda_permission` for `lambda:InvokeFunction`, with the principal "*" and '
                    "`invoked_via_function_url = true`, beside the one for `lambda:InvokeFunctionUrl`",
                    True,
                )
            for permission in invoking:
                if permission.value("principal") == '"*"' and permission.value("invoked_via_function_url") != "true":
                    yield (
                        permission.path,
                        f"`{permission.type}.{permission.name}` lets everybody with an AWS account start the function past "
                        "its address. It needs `invoked_via_function_url = true`",
                        True,
                    )
        if one.kind == "resource" and one.type == "aws_lambda_function" and one.value("package_type") == '"Image"':
            name = f"`{one.type}.{one.name}`"
            if one.value("timeout") is None:
                yield one.path, f"{name} has no `timeout`, so it is stopped after 3 seconds. A server needs 30", True
            if one.value("memory_size") is None:
                yield one.path, f"{name} has no `memory_size`, so it gets 128 MB. A server needs 512 or more", True
            if not any(log.type == "aws_cloudwatch_log_group" and "/aws/lambda/" in log.body for log in module):
                yield (
                    one.path,
                    f"{name} would make its own log, which is kept for ever and stays behind when everything is taken down. "
                    'Make the `aws_cloudwatch_log_group` "/aws/lambda/…" with the name of the function in the module',
                    True,
                )
        if one.type == "aws_lambda_function" and one.value("reserved_concurrent_executions") not in {None, "-1"}:
            yield (
                one.path,
                f"`{one.type}.{one.name}` reserves part of what the account may run at once. A new account has 10 of it in "
                "all and AWS refuses to reserve any, so leave `reserved_concurrent_executions` out",
                False,
            )


def _about_kept_files(module: Sequence[Block]) -> Iterator[tuple[str, str, bool]]:
    """Files a container writes and needs again, on a network disk that every new task mounts."""
    mounts = [one for one in module if one.type == "aws_ecs_task_definition" and "efs_volume_configuration" in one.body]
    targets = [one.name for one in module if one.kind == "resource" and one.type == "aws_efs_mount_target"]
    for one in mounts:
        if "access_point_id" in one.body and not re.search(r'transit_encryption\s*=\s*"ENABLED"', one.body):
            yield (
                one.path,
                "AWS refuses an EFS access point without encryption on the way. Write `transit_encryption = "
                '"ENABLED"` into `efs_volume_configuration`, beside `authorization_config`',
                True,
            )
    for one in module if mounts else ():
        if one.kind != "resource" or one.type != "aws_ecs_service":
            continue
        if targets and "aws_efs_mount_target" not in (one.value("depends_on") or ""):
            yield (
                one.path,
                f"`aws_ecs_service.{one.name}` may start before its files can be reached, and then its tasks fail. Give it "
                f"`depends_on = [aws_efs_mount_target.{targets[0]}]`",
                False,
            )
        if one.value("desired_count") == "1" and one.value("deployment_maximum_percent") != "100":
            yield (
                one.path,
                "while a new version starts, the old one still runs and writes into the same files. When only one may, set "
                "`deployment_maximum_percent = 100` and `deployment_minimum_healthy_percent = 0`",
                False,
            )


def _secrets(module: Sequence[Block]) -> dict[tuple[str, str], tuple[Block, str, str | None]]:
    """Every write-only value, by where it is: what it is set to, and its version."""
    return {
        (f"{one.type}.{one.name}", setting): (one, one.value(setting) or "", one.value(f"{setting}_version"))
        for one in module
        if one.kind == "resource"
        for setting in re.findall(r"^[ \t]*(\w+_wo)[ \t]*=", one.body, re.M)
    }


def _about_secrets_sent_again(module: Sequence[Block], before: Sequence[Block]) -> Iterator[tuple[str, str, bool]]:
    """OpenTofu never sees what a write-only value was, so it sends one again only when its version is another."""
    now, then = _secrets(module), _secrets(before)
    raised = {at for at in now.keys() & then.keys() if now[at][2] != then[at][2]}
    for at in now.keys() & then.keys():
        where, setting = at
        one, value, version = now[at]
        made = set(re.findall(r"ephemeral\.[\w-]+\.[\w-]+", value))
        beside = sorted(k for k in now if k != at and made & set(re.findall(r"ephemeral\.[\w-]+\.[\w-]+", now[k][1])))
        if value != then[at][1] and at not in raised:
            others = "".join(
                f", and with it `{s}_version` of `{w}`, because the random value is another one each time"
                for w, s in beside
            )
            yield (
                one.path,
                f"`{where}` has another `{setting}` than before and the same version ({version}), so the old value would stay "
                f"in the account. Raise `{setting}_version`{others}",
                True,
            )
        elif at not in raised and any(k in raised for k in beside):
            yield (
                one.path,
                f"`{where}` shares a random value with something whose version was raised, and that value is another one each "
                f"time. Raise its `{setting}_version` as well, or the two no longer agree",
                True,
            )


#: What holds data, and the setting that keeps it unreadable for whoever gets hold of the disk. It costs nothing.
_ENCRYPTED: Final = {
    "aws_db_instance": "storage_encrypted",
    "aws_rds_cluster": "storage_encrypted",
    "aws_docdb_cluster": "storage_encrypted",
    "aws_efs_file_system": "encrypted",
    "aws_elasticache_replication_group": "at_rest_encryption_enabled",
}
#: The host in an address, with whatever is filled into it.
_HOST: Final = re.compile(
    r"\b(?:https?|tcp|rediss?|postgres(?:ql)?|mysql|mongodb|amqps?|nats|kafka)://(?:[^\s\"/@]*@)?(?P<host>(?:\$\{[^}]*\}|[\w.-])+)"
)
#: The name of a bucket that is made of nothing but the project's own words. One like a domain belongs to its owner.
_MAY_BE_TAKEN: Final = re.compile(r'(?:var|local)\.\w+|"(?:\$\{\s*(?:var|local)\.\w+\s*\}|[\w-])+"')


def _is_ones_own(name: str, module: Sequence[Block]) -> bool:
    """What a local in the name stands for has something in it that only this account has."""
    known = [one for one in module if one.kind == "locals"]
    meant = (one.value(local) or "" for local in re.findall(r"local\.(\w+)", name) for one in known)
    return any(re.search(r"\b(?:data|random_\w+|aws_\w+)\.", text) for text in meant)


_MAKES_NAMES: Final = re.compile(r"service_connect_configuration|service_registries")


_POSTGRES: Final = re.compile(r"\bpostgres(?:ql)?(?:\+\w+)?://[^\s\"]+")


def _wants_encryption(one: Block) -> bool:
    if one.kind != "resource" or one.type != "aws_db_instance" or '"postgres"' not in (one.value("engine") or ""):
        return False
    version = one.value("engine_version")
    if version is None:
        return True  # AWS takes a new one
    written = re.match(r'"(\d+)', version)
    return written is not None and int(written[1]) >= 15


def _leads_nowhere(host: str) -> bool:
    """A name of one word. In AWS nobody knows what a service is called, unless the module makes its name known."""
    filled_in = re.findall(r"\$\{([^}]*)\}", host)
    written = re.sub(r"\$\{[^}]*\}", "", host)
    if not written or "." in written or host in {"localhost", "host"}:
        return False
    return all(re.match(r"\s*(?:var|local)\.", one) for one in filled_in)


def _about_data(module: Sequence[Block]) -> Iterator[tuple[str, str, bool]]:
    """Where data is kept and how it is reached: what an engineer looks at before anything is made."""
    tasks = [one for one in module if one.kind == "resource" and one.type == "aws_ecs_task_definition"]
    wants_encryption = any(map(_wants_encryption, module)) and not any("rds.force_ssl" in one.body for one in module)
    named = any(one.type.startswith("aws_service_discovery") or _MAKES_NAMES.search(one.body) for one in module)
    for one in module:
        if one.kind != "resource":
            continue
        where = f"`{one.type}.{one.name}`"
        name = one.value("bucket") if one.type == "aws_s3_bucket" else None
        if name is not None and _MAY_BE_TAKEN.fullmatch(name) and not _is_ones_own(name, module):
            yield (
                one.path,
                f"{where} is called {name}, and the names of buckets are shared by everybody who uses AWS, so somebody has it "
                "already. Write `bucket_prefix` with a hyphen at the end instead of `bucket`, and AWS adds the rest",
                True,
            )
        if one.value("publicly_accessible") == "true":
            yield (
                one.path,
                f"{where} is open to the internet. Leave `publicly_accessible` out: what runs in the same network reaches it "
                "without",
                True,
            )
        if (setting := _ENCRYPTED.get(one.type)) and (one.value(setting) or "false") == "false":
            yield (
                one.path,
                f"{where} keeps its data readable on the disk. Write `{setting} = true`: it costs nothing, and it cannot be "
                "switched on later without making the thing anew",
                False,
            )
        for secret in re.findall(r"^[ \t]*(\w+_wo)[ \t]*=", one.body, re.M):
            if one.value(f"{secret}_version") is None:
                yield (
                    one.path,
                    f"{where} has `{secret}` without its version, which the provider refuses. Write `{secret}_version = 1`",
                    True,
                )
        if wants_encryption and any("ssl" not in address for address in _POSTGRES.findall(one.body)):
            yield (
                one.path,
                f"{where} has an address of PostgreSQL without `sslmode`. PostgreSQL 15 and newer in RDS refuse a connection "
                'that is not encrypted ("no pg_hba.conf entry … no encryption"). Add `?sslmode=require`, or '
                "`?sslmode=no-verify` for node-postgres, or `?ssl=require` for asyncpg",
                True,
            )
        for port in sorted(set(re.findall(r"://(?:[^\s\"/@]*@)?(?:localhost|127\.0\.0\.1):(\d+)", one.body))):
            listening = [t for t in tasks if re.search(rf"\bcontainerPort\"?\s*[=:]\s*{port}\b", t.body)]
            beside = one in listening or any(len(re.findall(r"\bimage\"?\s*[=:]", t.body)) > 1 for t in listening)
            if listening and not beside:
                yield (
                    one.path,
                    f"{where} speaks of localhost:{port}, and what listens there runs in a task of its own "
                    f"(`{listening[0].type}.{listening[0].name}`). localhost is only what is in the same task. Move that "
                    "container into the task that needs it, and remove its own service",
                    True,
                )
        if not named:
            for host in sorted({found["host"] for found in _HOST.finditer(one.body)}):
                if _leads_nowhere(host):
                    yield (
                        one.path,
                        f"{where} speaks of an address at `{host}`, and in AWS nobody knows that name. Use the address a "
                        "resource of the module has, put both containers into one task and say localhost, or make the name "
                        "known with ECS Service Connect",
                        True,
                    )


def _number(value: str | None) -> int | None:
    found = re.fullmatch(r'"?(\d+)"?', value or "")
    return int(found[1]) if found else None
