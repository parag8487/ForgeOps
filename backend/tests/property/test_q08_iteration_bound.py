# SPDX-License-Identifier: Apache-2.0
"""Property Q-08: a run ends. Whatever a model answers, it is asked to write no more often than the bound allows."""

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from .generation_support import Model, block, order_for, written

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]


@given(bound=st.integers(min_value=1, max_value=3), answers=st.lists(st.text(max_size=80), min_size=4, max_size=4))
@example(bound=1, answers=["}", "", "", ""])
@settings(deadline=None, max_examples=40)
async def test_property_q08_iteration_bound_termination(bound: int, answers: list[str]) -> None:
    replies = iter(answers)
    # Broken JSON in every reply, so no attempt can be accepted and only the bound can end the run. Nothing that follows a
    # brace and a comma makes it whole. After a brace alone, `}` did.
    model = Model(lambda _i: block("settings.json", "{," + next(replies)))
    outcome, _ = await written(model, order_for(["settings.json"]), max_attempts=bound)
    assert model.writings <= bound
    assert outcome.iterations_used <= bound
    assert outcome.status == "failed" and outcome.files == []
