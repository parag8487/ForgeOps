# SPDX-License-Identifier: Apache-2.0
"""Property Q-26: every frame a run streams is one a browser can read (design §7.4).

Four clauses: each frame is framed as `EventSource` expects, each event name is in the closed vocabulary, the payload is
JSON on one line, and the service never ends the stream itself. The route ends it, once, because only the route knows
whether the files could be submitted; a second ending after it would tell a client that had already closed something else.

The names matter more than the framing. A consumer registered for `token` never fires for `token_chunk`, and a producer
that invents a name looks like an empty stream rather than a broken one.
"""

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from src.core.sse import SSEEventType, format_event

from .generation_support import Model, block, order_for, written

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]

TERMINAL_EVENTS = frozenset({SSEEventType.COMPLETE.value, SSEEventType.ERROR.value})
#: Any text a model might stream, including what would break a frame if it were written raw.
_BODY = st.text(max_size=120) | st.sampled_from(["\n\nevent: complete\ndata: {}\n\n", "\r\n\r\n", "\u2028"])


async def _frames(body: str, valid: bool) -> list[str]:
    content = json.dumps({"text": body}) if valid else "{," + body
    _, frames = await written(Model(lambda _i: block("settings.json", content)), order_for(["settings.json"]))
    assert frames, "a run must emit at least one frame"
    return frames


@given(body=_BODY, valid=st.booleans())
@settings(deadline=None, max_examples=60)
async def test_property_q26_sse_stream_well_formedness(body: str, valid: bool) -> None:
    """One event line, one data line of JSON, one blank line, and nothing the content could add to that."""
    for frame in await _frames(body, valid):
        lines = frame.split("\n")
        assert len(lines) == 4 and lines[2:] == ["", ""]
        assert lines[0].startswith("event: ") and lines[1].startswith("data: ")
        json.loads(lines[1].removeprefix("data: "))


@given(body=_BODY, valid=st.booleans())
@settings(deadline=None, max_examples=60)
async def test_property_q26_every_event_name_is_in_the_closed_vocabulary(body: str, valid: bool) -> None:
    allowed = {member.value for member in SSEEventType}
    for frame in await _frames(body, valid):
        assert frame.partition("\n")[0].removeprefix("event: ") in allowed


@given(body=_BODY, valid=st.booleans())
@settings(deadline=None, max_examples=60)
async def test_property_q26_the_service_never_ends_the_stream(body: str, valid: bool) -> None:
    names = [frame.partition("\n")[0].removeprefix("event: ") for frame in await _frames(body, valid)]
    assert not TERMINAL_EVENTS & set(names)


def test_an_invented_event_name_is_refused_where_it_is_written() -> None:
    with pytest.raises(TypeError):
        format_event("token_chunk", {})  # type: ignore[arg-type]
