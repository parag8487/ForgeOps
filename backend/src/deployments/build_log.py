# SPDX-License-Identifier: Apache-2.0
"""What a platform printed while it built, and the lines in it that say why it failed.

Vercel's own message about a failed build is the command it ran, which says nothing. The reason stands in the output, and
without it a repair can only guess: it once guessed three times that the folder was wrong.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Final

import httpx

logger = logging.getLogger(__name__)

#: The most of an output that is kept. The end of it is where a build fails.
MOST_CHARS: Final = 24_000
_ESCAPES: Final = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
#: The first line of a failure, in the words of the usual tools.
_FAILS: Final = re.compile(
    r"^\s*(?:error|fatal|failed|failure|panic|traceback|exception)\b|\bfailed to\b|\berror(?:\s+\w+)?:|\bnpm (?:error|ERR!)|\bERR_\w+|"
    r"\bcannot find\b|\bcould not (?:be )?(?:find|found|resolve|read)|\bmodule not found\b|\bis not (?:defined|assignable|recognized)|\bexit(?:ed with)? (?:code|status):? [1-9]",
    re.I,
)
#: Lines that hold such a word and are no failure.
_HARMLESS: Final = re.compile(
    r"\bwarn(?:ing)?\b|\b0 errors?\b|\bno errors?\b|deprecated|vulnerabilit|error-?(?:boundary|page|handler)", re.I
)


def reason_in(output: str, *, lines: int = 14) -> str:
    """The first thing that went wrong and what follows it. Empty when nothing looks like a failure."""
    kept = [line.rstrip() for line in _ESCAPES.sub("", output).splitlines()]
    at = next((i for i, line in enumerate(kept) if _FAILS.search(line) and not _HARMLESS.search(line)), None)
    if at is None:
        return ""
    return "\n".join(line for line in kept[at : at + lines * 2] if line.strip())[:1600].strip()


async def vercel_output(client: httpx.AsyncClient, headers: dict[str, str], deployment: str) -> str:
    """Everything a build at Vercel has printed, oldest first. Empty when Vercel does not give it."""
    try:
        answer = await client.get(
            f"https://api.vercel.com/v3/deployments/{deployment}/events",
            params={"builds": "1", "limit": "-1"},
            headers=headers,
            timeout=httpx.Timeout(30.0, connect=10.0),
        )
        events: Any = answer.json() if answer.is_success else []
    except (httpx.HTTPError, ValueError) as error:
        logger.info("the output of the build %s could not be read: %s", deployment, type(error).__name__)
        return ""
    texts = []
    for event in events if isinstance(events, list) else []:
        if isinstance(event, dict):
            said = event.get("text") or (event.get("payload") or {}).get("text")
            if isinstance(said, str):
                texts.append(said.rstrip("\n"))
    return _ESCAPES.sub("", "\n".join(texts))[-MOST_CHARS:]
