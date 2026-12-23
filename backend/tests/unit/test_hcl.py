# SPDX-License-Identifier: Apache-2.0
"""What models get wrong in OpenTofu files again and again is put right without asking them again."""

from __future__ import annotations

import pytest
from src.core.hcl import one_setting_a_line


@pytest.mark.parametrize(
    ("written", "meant"),
    [
        # The four lines a real model wrote into one module.
        (
            '  health_check { path = "/live", port = "7070", matcher = "204" }',
            '  health_check {\n    path = "/live"\n    port = "7070"\n    matcher = "204"\n  }',
        ),
        (
            "  deployment_circuit_breaker { enable = true, rollback = true }",
            "  deployment_circuit_breaker {\n    enable = true\n    rollback = true\n  }",
        ),
        (
            '    forwarded_values { query_string = true, cookies { forward = "all" } }',
            '    forwarded_values {\n      query_string = true\n      cookies { forward = "all" }\n    }',
        ),
        (
            '  restrictions { geo_restriction { restriction_type = "none" } }',
            '  restrictions {\n    geo_restriction { restriction_type = "none" }\n  }',
        ),
        (
            'variable "port" { type = number, default = 80 } # the usual one',
            'variable "port" {\n  type = number\n  default = 80\n} # the usual one',
        ),
        ("a { b { c = 1 } d { e = 2 } }", "a {\n  b { c = 1 }\n  d { e = 2 }\n}"),
    ],
)
def test_a_block_on_one_line_holds_one_setting(written: str, meant: str) -> None:
    before, after = "# above\n", "\n# below\n"
    assert one_setting_a_line(before + written + after) == before + meant + after
    assert one_setting_a_line(before + meant + after) == before + meant + after, "and then it is right"


@pytest.mark.parametrize(
    "right",
    [
        'variable "name" { type = string }',
        "lifecycle { ignore_changes = [desired_count, tags] }",
        'backend "s3" {}',
        'principals = { type = "Service", identifiers = ["ecs-tasks.amazonaws.com"] }',
        'labels { text = "a, b { c } , d" }',
        "locals { tags = { a = 1, b = 2 } }",
        'x { y = "${join(", ", var.names)}" }',
        "user_data = <<-EOT\n  server { listen 80, a = 1, b { c } }\n  EOT",
        "# health_check { path = 1, port = 2 }",
        "health_check { path = 1, port = 2",
    ],
)
def test_what_is_right_or_something_else_stays_as_it_is(right: str) -> None:
    assert one_setting_a_line(right + "\n") == right + "\n"
