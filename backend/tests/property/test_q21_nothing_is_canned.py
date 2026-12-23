# SPDX-License-Identifier: Apache-2.0
"""Property Q-21: every delivered byte was written by the model, for a file somebody approved.

There is no template to be valid any more. What has to hold instead is that nothing takes the place of one: whatever the
model writes is delivered unchanged, what it does not write is not delivered, and what nobody asked for is dropped.
"""

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from .generation_support import Model, block, order_for, written

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]

_NAMES = st.lists(st.from_regex(r"[a-z]{1,8}(/[a-z]{1,8})?", fullmatch=True), min_size=1, max_size=4, unique=True)


@given(
    names=_NAMES,
    values=st.lists(st.integers(), min_size=4, max_size=4),
    writes=st.lists(st.booleans(), min_size=4, max_size=4),
)
@settings(deadline=None, max_examples=60)
async def test_property_q21_only_what_the_model_wrote_is_delivered(
    names: list[str], values: list[int], writes: list[bool]
) -> None:
    approved = [f"{name}.json" for name in names]
    bodies = {path: json.dumps({"value": value}) for path, value in zip(approved, values, strict=False)}
    answered = [path for path, does in zip(approved, writes, strict=False) if does]
    reply = "".join(block(path, bodies[path]) for path in answered) + block("nobody/asked.json", "{}")
    outcome, _ = await written(Model(lambda _i: reply), order_for(approved))
    assert {f.path: f.content for f in outcome.files} == (
        {p: bodies[p] + "\n" for p in approved} if len(answered) == len(approved) else {}
    )
    assert outcome.status == ("accepted" if len(answered) == len(approved) else "failed")
    assert set(outcome.drafts) <= set(answered)
    assert outcome.dropped == ["nobody/asked.json"]
