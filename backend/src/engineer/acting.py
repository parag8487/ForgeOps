# SPDX-License-Identifier: Apache-2.0
"""How an answer of the engineer says that something is to be done, and the made-up values it can fill in."""

from __future__ import annotations

import json
import re
import secrets
from typing import Any, Final

#: The end of an answer that does something: a fence of its own, so it can be told from text.
FENCE: Final = "```do"
_BLOCK: Final = re.compile(r"```do\s*\n(.*?)(?:```|\Z)", re.S)


#: A folder of Windows is often written as it is spoken, with one backslash, where JSON wants every backslash twice.
_LONE_BACKSLASH: Final = re.compile(r'\\\\|\\"|\\')


def visible_part(answer: str) -> str:
    """The answer without the block."""
    return answer.split(FENCE, 1)[0].rstrip()


class AsItIsWritten:
    """Passes an answer on while it is being written, and holds back what may be the beginning of the block."""

    def __init__(self) -> None:
        self._all = ""
        self._shown = 0

    def feed(self, more: str) -> str:
        self._all += more
        end = self._all.find(FENCE)
        if end < 0:
            end = len(self._all)
            tail = self._all[-len(FENCE) :]
            for size in range(min(len(FENCE), len(tail)), 0, -1):
                if FENCE.startswith(tail[-size:]):
                    end -= size
                    break
        new = self._all[self._shown : end]
        self._shown = max(self._shown, end)
        return new


def block_of(answer: str) -> dict[str, Any] | None:
    """What an answer wants done, or None when it only says something."""
    match = _BLOCK.search(answer)
    if match is None:
        return None
    written = match.group(1).strip()
    for text in (written, _LONE_BACKSLASH.sub(lambda found: "\\\\" if found[0] != '\\"' else found[0], written)):
        try:
            wanted = json.loads(text)
        except ValueError:
            continue
        return wanted if isinstance(wanted, dict) else None
    return None


def wants_something(answer: str) -> bool:
    """It has an order at its end, and not only words or a question."""
    wanted = block_of(answer)
    return is_unreadable(answer) if wanted is None else bool(wanted.get("steps"))


def is_unreadable(answer: str) -> bool:
    """It wants something done and nobody can read what. Its words promise it all the same, so it has to be asked again."""
    return _BLOCK.search(answer) is not None and block_of(answer) is None


def question_of(answer: str) -> dict[str, Any] | None:
    """What the engineer has to know before it can go on, with what can be chosen. None when it asks nothing."""
    wanted = block_of(answer)
    if wanted is None or not isinstance(wanted.get("options"), list) or wanted.get("steps"):
        return None
    options = list(dict.fromkeys(str(one).strip()[:160] for one in wanted["options"] if str(one).strip()))[:6]
    asked = str(wanted.get("question") or "").strip()[:300]
    return (
        {"ask": asked, "options": options, "many": wanted.get("many") is True} if asked and len(options) > 1 else None
    )


_ONLY_RANDOM: Final = re.compile(
    r"SECRET|PASSW(?:OR)?D|SALT|PEPPER|SIGNING|ENCRYPTION|SESSION|JWT|(?:^|_)APP_KEY$", re.I
)


def placeholder(name: str) -> str:
    """A made-up value an application accepts: an address where one is expected, and enough random letters for a secret."""
    upper = name.upper()
    if re.search(r"(?:DATABASE|POSTGRES|PG).*(?:URL|URI|DSN)", upper):
        return "postgresql://localhost:5432/placeholder"
    if re.search(r"MONGO.*(?:URL|URI|DSN)", upper):
        return "mongodb://localhost:27017/placeholder"
    if re.search(r"REDIS.*(?:URL|URI)", upper):
        return "redis://localhost:6379"
    if re.search(r"(?:URL|URI|ORIGIN|ENDPOINT)$", upper):
        return "http://localhost:3000"
    if re.search(r"(?:EMAIL|MAIL_FROM|_USER|USERNAME)$", upper):
        return "placeholder@example.com"
    if upper.endswith("PORT"):
        return "3000"
    if re.search(r"(?:_ID|REGION|BUCKET|NAME|HOST)$", upper):
        return f"placeholder-{upper.lower().replace('_', '-')}"
    if _ONLY_RANDOM.search(upper) and not re.search(r"API|CLIENT|TOKEN|GMAIL|SMTP", upper):
        return secrets.token_urlsafe(32)
    if upper.startswith("ABLY"):  # its library refuses a key that is not made of these three parts
        return "placeholder.placeholder:placeholder"
    return f"placeholder-{upper.lower().replace('_', '-')}"
