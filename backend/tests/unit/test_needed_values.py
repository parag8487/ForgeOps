# SPDX-License-Identifier: Apache-2.0
"""What the user is asked for is what the finished files have no value for, and nothing else."""

from __future__ import annotations

from src.core.needed_values import with_needed_values
from src.core.plan_contract import DeliveryStep

COMPOSE = """
services:
  db: {image: "postgres:16-alpine", environment: {POSTGRES_PASSWORD: "${DB_PASSWORD:?set it}"}}
  api:
    build: .
    command: sh -c 'echo $$HOME && node server.js'   # $NOT_A_VARIABLE, this is a comment
    environment:
      DATABASE_URL: postgres://LOGIN@db:5432/shop
      SESSION_SECRET: ${SESSION_SECRET}
      LOG_LEVEL: ${LOG_LEVEL:-info}
      SENTRY: ${SENTRY_DSN:+on}
      STRIPE_KEY:
  worker:
    build: .
    environment:
      - MAIL_TOKEN
      - QUEUE=emails
""".replace("LOGIN", "shop:${DB_PASSWORD}")


def _step(kind: str, *names: str, files: tuple[str, ...] = (), **settings: object) -> DeliveryStep:
    return DeliveryStep.model_validate(
        {"kind": kind, "title": "t", "files": list(files), "settings": {"environment": list(names), **settings}}
    )


def _asked(step: DeliveryStep, **bodies: str) -> list[str]:
    [result] = with_needed_values([step], {path.replace("__", "."): body for path, body in bodies.items()})
    return result.settings.environment


def test_a_compose_file_is_asked_what_it_has_no_value_for() -> None:
    """The first live run asked for the address of a database that was one of the services it had just written."""
    step = _step("compose", "DATABASE_URL", "REDIS_URL", "SESSION_SECRET", files=("compose.yaml", "Dockerfile"))
    assert _asked(step, compose__yaml=COMPOSE, Dockerfile="FROM node:22") == [
        "SESSION_SECRET",
        "DB_PASSWORD",
        "MAIL_TOKEN",
        "STRIPE_KEY",
    ]


def test_what_cannot_be_read_is_left_as_it_was_planned() -> None:
    planned = ["DATABASE_URL"]
    assert _asked(_step("compose", *planned, files=("compose.yaml",)), compose__yaml="services: [") == planned
    assert _asked(_step("compose", *planned, files=("compose.yaml",))) == planned, "the file is not there"
    assert _asked(_step("docker", *planned, files=("Dockerfile",)), Dockerfile="FROM node:22") == planned
    assert _asked(_step("helm", *planned, directory="chart", secret="s")) == planned


KUBERNETES = """
apiVersion: apps/v1
kind: Deployment
spec:
  template:
    spec:
      containers:
        - name: api
          env:
            - {name: DATABASE_URL, value: "postgres://db:5432/shop"}
            - {name: SESSION, valueFrom: {secretKeyRef: {name: shop-secret, key: SESSION_SECRET}}}
            - {name: SENTRY, valueFrom: {secretKeyRef: {name: shop-secret, key: SENTRY_DSN, optional: true}}}
            - {name: OTHER, valueFrom: {secretKeyRef: {name: somebody-elses, key: X}}}
---
kind: Service
"""


def test_a_manifest_is_asked_which_keys_it_reads_from_the_secret() -> None:
    step = _step("kubernetes", "DATABASE_URL", "SESSION_SECRET", files=("k8s.yaml",), secret="shop-secret")
    assert _asked(step, k8s__yaml=KUBERNETES) == ["SESSION_SECRET"]
    whole = KUBERNETES.replace(
        "          env:", "          envFrom: [{secretRef: {name: shop-secret}}]\n          env:"
    )
    assert _asked(step, k8s__yaml=whole) == ["DATABASE_URL", "SESSION_SECRET"], "it takes everything there is"


def test_a_module_is_asked_which_variables_have_no_default() -> None:
    module = """
variable "region" { default = "eu-central-1" }
variable "db_password" {
  type      = string
  sensitive = true
  validation { condition = length(var.db_password) > 8 }
}
"""
    step = _step("opentofu", "AWS_ACCESS_KEY_ID", "TF_VAR_region", "TF_VAR_gone", directory="infra")
    [result] = with_needed_values([step], {"infra/main.tf": module, "other/x.tf": 'variable "no" {}'})
    assert result.settings.environment == ["AWS_ACCESS_KEY_ID", "TF_VAR_db_password"]
