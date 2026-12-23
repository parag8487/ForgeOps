# SPDX-License-Identifier: Apache-2.0
"""A module for AWS is looked at before anybody is asked to pay for it.

The good example is the one that `agent/internal/executor/pretend_aws_test.go` carries out against a simulated AWS, from an
empty account to an empty account. What is wrong with the others would only have been found after half of it was made.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from src.core.aws_module import blocks, made_parameters, module_problems, platform_of, read_parameters
from src.core.needed_values import with_needed_values
from src.core.plan_contract import DeliveryStep

SHOP = (
    Path(__file__).resolve().parents[3] / "agent" / "internal" / "executor" / "testdata" / "shop" / "infra" / "main.tf"
).read_text(encoding="utf-8")
SETTINGS = {
    "directory": "infra",
    "cloud": "aws",
    "environment": ["SESSION_SECRET"],
    "images": [{"name": "web", "dockerfile": "Dockerfile"}],
}
DATABASE = """
ephemeral "random_password" "database" { length = 32 }
resource "aws_db_instance" "main" {
  password_wo         = ephemeral.random_password.database.result
  password_wo_version = 1
}
resource "aws_ssm_parameter" "database" {
  name             = "${var.secrets_path}/DATABASE_URL"
  value_wo         = "postgres://LOGIN@${aws_db_instance.main.endpoint}/shop"
  value_wo_version = 1
  lifecycle { replace_triggered_by = [aws_db_instance.main] }
}
locals { secrets = { DATABASE_URL = "${var.secrets_path}/DATABASE_URL", STRIPE_KEY = "${var.secrets_path}/STRIPE_KEY" } }
""".replace("LOGIN", "shop:${ephemeral.random_password.database.result}")


def _step(**settings: object) -> DeliveryStep:
    return DeliveryStep.model_validate(
        {"kind": "opentofu", "title": "Run it on AWS", "files": ["infra/main.tf"], "settings": SETTINGS | settings}
    )


def _problems(module: str, **settings: object) -> list[tuple[str, bool]]:
    found = module_problems(_step(**settings), {"infra/main.tf": module, "infra/deeper/other.tf": 'backend "local" {}'})
    assert all(path == "infra/main.tf" for path, _, _ in found)
    return [(message, blocking) for _, message, blocking in found]


def test_a_module_that_went_through_its_whole_life_has_nothing_against_it() -> None:
    assert _problems(SHOP) == []


@pytest.mark.parametrize(
    ("before", "after", "says", "stops"),
    [
        ('backend "s3" {}', "", "nobody would remember what it has made", True),
        ('backend "s3" {}', 'backend "local" {}', "nobody would remember what it has made", True),
        ('backend "s3" {}', 'backend "s3" { bucket = "mine" }', "with nothing in it", True),
        ('provider "aws" {}', 'provider "aws" {\n  region = "ap-south-1"\n}', "is fixed to", True),
        ('provider "aws" {}', 'provider "aws" {\n  profile = "work"\n}', "ForgeOps signs in", True),
        ('variable "image_web" { type = string }', "", 'no variable "image_web"', True),
        ("SESSION_SECRET", "SESSION_KEY", "nothing in the module reads it", True),
        ("memory                   = 512", "memory = 3072", "only 512 to 2048 in steps of 512", True),
        ("cpu                      = 256", "cpu = 300", "has no 300 CPU units", True),
        (
            "desired_count   = 1",
            "desired_count = 1\n  wait_for_steady_state = true",
            "says why when it does not start",
            True,
        ),
        ('output "url"', 'resource "null_resource" "url"', "runs a program on the user's computer", True),
        ('output "url"', 'resource "aws_ecr_repository" "url"', "keeps the images in one of its own", False),
        ("retention_in_days = 14", "", "keeps every line for ever", False),
        ('output "url"', 'resource "aws_nat_gateway" "url"', "costs more every month", False),
        ('data "aws_vpc" "default" {\n  default = true', 'data "aws_ssm_parameter" "s" {\n  name = var.secrets_path', "into the state", False),
    ],
)  # fmt: skip
def test_what_would_not_work_is_said_before_anything_is_made(before: str, after: str, says: str, stops: bool) -> None:
    assert before in SHOP
    found = _problems(SHOP.replace(before, after))
    assert any(says in message and blocking is stops for message, blocking in found), found


def test_files_that_have_to_stay_are_kept_where_a_task_can_reach_them() -> None:
    """Seen live, in a module that was right apart from these. AWS says the first after everything else was made, and
    the other two only when it is too late."""
    volume = """  volume {
    name = "links"
    efs_volume_configuration {
      file_system_id = aws_efs_file_system.links.id
      authorization_config { access_point_id = aws_efs_access_point.links.id }
    }
  }
"""
    target = 'resource "aws_efs_mount_target" "links" {\n  for_each = toset(data.aws_subnets.default.ids)\n}\n'
    keeps = SHOP.replace("  container_definitions", volume + "  container_definitions", 1) + target
    encrypted = 'transit_encryption = "ENABLED"\n      authorization_config'
    found = _problems(keeps)
    assert [stops for _, stops in found] == [True, False, False], found
    for said, (message, _) in zip(
        ("transit_encryption", "depends_on", "deployment_maximum_percent"), found, strict=True
    ):
        assert said in message
    careful = "desired_count = 1\n  deployment_minimum_healthy_percent = 0\n  deployment_maximum_percent = 100\n"
    careful += "  depends_on = [aws_efs_mount_target.links]"
    right = keeps.replace("authorization_config", encrypted).replace("desired_count   = 1", careful)
    assert _problems(right) == []


@pytest.mark.parametrize(
    "module",
    [
        SHOP.replace('provider "aws" {}', 'provider "aws" {\n  region = var.region\n}'),
        SHOP + 'provider "aws" {\n  alias  = "certificates"\n  region = "us-east-1"\n}\n',
        SHOP + '# provider "aws" { region = "ap-south-1" }\n/* backend "local" {} */\n',
        SHOP.replace("cpu                      = 256", "cpu = var.cpu"),
    ],
)
def test_what_is_right_is_left_alone(module: str) -> None:
    assert _problems(module) == []


def test_a_website_needs_the_outputs_that_say_where_it_goes() -> None:
    site = {"directory": "public", "bucket": "site_bucket", "distribution": "site_id"}
    assert [m for m, _ in _problems(SHOP, sites=[site])] == [
        f'the website is sent to what the output "{name}" says, and there is no such output'
        for name in ("site_bucket", "site_id")
    ]
    outputs = 'output "site_bucket" { value = "b" }\noutput "site_id" { value = "d" }\n'
    assert _problems(SHOP + outputs, sites=[site]) == []


def test_another_cloud_is_none_of_its_business() -> None:
    step = _step(cloud=None)
    assert module_problems(step, {"infra/main.tf": 'provider "google" {}'}) == []
    assert module_problems(_step(), {"README.md": "nothing was written yet"}) == []


def test_nobody_is_asked_for_what_forgeops_or_the_module_knows() -> None:
    module = SHOP + 'variable "region" { type = string }\nvariable "alarm_email" { type = string }\n' + DATABASE
    [asked] = with_needed_values([_step(environment=["DATABASE_URL", "SESSION_SECRET"])], {"infra/main.tf": module})
    assert asked.settings.environment == ["SESSION_SECRET", "STRIPE_KEY", "TF_VAR_alarm_email"]


def test_an_image_has_the_name_the_module_calls_it_by() -> None:
    """The one who writes the module may name it differently than the plan, or the plan forgot that there is one."""

    def settled(*images: dict[str, str], **bodies: str) -> tuple[list[tuple[str, str]], list[str], list[str]]:
        step, files = (
            _step(images=list(images)),
            {"infra/main.tf": SHOP} | {k.replace("__", "/"): v for k, v in bodies.items()},
        )
        [result] = with_needed_values([step], files)
        said = [message for _, message, _ in module_problems(result, files)]
        return [(i.name, i.dockerfile) for i in result.settings.images], result.settings.environment, said

    right = ([("web", "Dockerfile")], ["SESSION_SECRET"], [])
    assert settled({"name": "app", "dockerfile": "Dockerfile"}) == right
    assert settled(Dockerfile="FROM node", README="text") == right
    images, asked, [said] = settled(Dockerfile="FROM node", worker__Dockerfile="FROM node")
    assert images == [] and asked == ["SESSION_SECRET"], "nobody can type an image"
    assert '"image_web"' in said


def test_what_is_no_secret_is_not_fetched_from_where_nobody_puts_it() -> None:
    """Seen live: the address a server listens on was to come from Parameter Store, and the code has a default for it."""
    reads = 'locals { from_store = ["${var.secrets_path}/LISTEN", "${var.secrets_path}/STRIPE_KEY"] }\n'
    [(said, stops)] = _problems(SHOP + reads)
    assert "LISTEN" in said and "plain" in said and stops
    assert _problems(SHOP + reads, environment=["SESSION_SECRET", "LISTEN"]) == [], "the user is asked for it"


def test_the_values_of_a_module_are_told_apart() -> None:
    module = list(blocks("infra/main.tf", DATABASE))
    assert made_parameters(module) == {"DATABASE_URL"}
    assert read_parameters(module) == {"DATABASE_URL", "STRIPE_KEY"}


def test_an_image_is_built_for_the_processor_it_runs_on() -> None:
    """A laptop builds for itself. On the other kind of processor the container ends at once, with `exec format error`."""

    def built(module: str, **image: str) -> str | None:
        step = _step(images=[{"name": "web", "dockerfile": "Dockerfile"} | image])
        [result] = with_needed_values([step], {"infra/main.tf": module})
        return result.settings.images[0].platform

    assert built(SHOP) == "linux/amd64"
    assert built(SHOP.replace('"X86_64"', '"ARM64"')) == "linux/arm64"
    assert built(SHOP, platform="linux/arm64") == "linux/arm64", "what was planned stays"
    assert platform_of([]) == "linux/amd64"


def test_a_comment_is_no_setting_and_a_web_address_is_no_comment() -> None:
    [output] = blocks("a.tf", 'output "url" { # {\n  value = "https://${x}#top" // }\n}\n')
    assert (output.type, output.value("value")) == ("url", '"https://${x}#top"')
    [task] = blocks("a.tf", 'resource "t" "n" {\n  list = [{\n    cpu = 1\n  }]\n  cpu = 2\n}\n')
    assert task.value("cpu") == "2" and task.value("memory") is None
