# SPDX-License-Identifier: Apache-2.0
"""A malformed plan is a 422 that names the field, not a 500 (2026-11-02)."""

from __future__ import annotations

import json

import pytest
from src.analysis.plan_analyzer.models import PlanDocument


class TestPlanShapeIsValidated:
    @pytest.mark.parametrize(
        ("plan", "message"),
        [
            ({"resource_changes": "not-a-list"}, "resource_changes must be a list"),
            ({"resource_changes": ["x"]}, "resource_changes[0] must be an object"),
            ({"resource_changes": [{"change": "x"}]}, "resource_changes[0].change must be an object"),
            ({"resource_changes": [{"change": {"actions": "delete"}}]}, "change.actions must be a list"),
        ],
    )
    def test_malformed_structures_are_rejected_with_the_field_named(self, plan: dict, message: str) -> None:
        with pytest.raises(ValueError, match=message.replace("[", r"\[").replace("]", r"\]")):
            PlanDocument.from_json(json.dumps({"format_version": "1.2", **plan}))

    def test_a_well_formed_plan_still_parses(self) -> None:
        doc = PlanDocument.from_json(
            json.dumps(
                {"format_version": "1.2", "resource_changes": [{"address": "a", "change": {"actions": ["create"]}}]}
            )
        )
        assert len(doc.resource_changes) == 1
