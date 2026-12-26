# SPDX-License-Identifier: Apache-2.0
"""Property Q-09: advice never blocks. A remark about a file that works is passed on and does not stop the file."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from src.generation import gate

from .generation_support import Model, block, order_for, written

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]


@given(remarks=st.lists(st.text(min_size=1, max_size=60), max_size=6), body=st.integers())
@settings(deadline=None, max_examples=40)
async def test_property_q09_rubric_non_interference(remarks: list[str], body: int) -> None:
    class Remarks:
        async def corrected(self, files: dict[str, str]) -> dict[str, str]:
            return files

        async def check(self, files: dict[str, str]) -> list[gate.Finding]:
            return [gate.Finding("settings.json", remark, blocking=False) for remark in remarks]

    model = Model(lambda _i: block("settings.json", f'{{"value": {body}}}'))
    outcome, _ = await written(model, order_for(["settings.json"]), references=Remarks())
    assert outcome.status == "accepted" and outcome.validation_passed
    assert [f.content for f in outcome.files] == [f'{{"value": {body}}}\n']
    assert {n["message"] for n in outcome.notes} == set(remarks)
