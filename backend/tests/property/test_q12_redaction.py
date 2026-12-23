# SPDX-License-Identifier: Apache-2.0
"""Property Q-12: a credential in a project file never reaches a provider, wherever in the project it is."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from .generation_support import Model, block, order_for, written

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]

_TAIL = st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", min_size=36, max_size=36)
_CREDENTIAL = st.one_of(
    _TAIL.map(lambda t: "gh" + "p_" + t),
    _TAIL.map(lambda t: "AI" + "za" + t[:35]),
    _TAIL.map(lambda t: "AK" + "IA" + t[:16].upper()),
    _TAIL.map(lambda t: "s" + "k-" + t),
)


@given(
    credential=_CREDENTIAL,
    before=st.text(max_size=40),
    after=st.text(max_size=40),
    path=st.sampled_from(["main.py", "a/b/config.js", "README.md"]),
)
@settings(deadline=None, max_examples=60)
async def test_q12_redaction_before_assembly(credential: str, before: str, after: str, path: str) -> None:
    model = Model(lambda _i: block("settings.json", "{}"))
    await written(model, order_for(["settings.json"], {path: f'{before}\nKEY = "{credential}"\n{after}'}))
    assert model.instructions
    for instruction in model.instructions:
        assert credential not in instruction, "a credential left this machine"
        assert path in instruction, "the file itself should still have been shown"
