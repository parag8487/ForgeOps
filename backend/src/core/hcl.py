# SPDX-License-Identifier: Apache-2.0
"""Puts right what is wrong with the form of an OpenTofu file, and leaves what it says alone.

Models write several settings into one line, `health_check { path = "/", port = 80 }`, which OpenTofu refuses. What was
meant is certain, so nobody has to be asked again.
"""

from __future__ import annotations

import re
from typing import Final

#: How the names of OpenTofu files end.
OPENTOFU: Final = (".tf", ".tofu")
#: `name "label" { … }` on one line, with a comment behind it at most. An assignment has a `=` and is not meant.
_ONE_LINE: Final = re.compile(
    r'^(?P<indent>[ \t]*)(?P<head>[A-Za-z_][\w-]*(?:[ \t]+"[^"\n]*")*)[ \t]*\{(?P<body>.*)\}(?P<rest>[ \t]*(?:(?:#|//).*)?)$'
)
_BLOCK: Final = re.compile(r'^[A-Za-z_][\w-]*(?:[ \t]+"[^"\n]*")*[ \t]*\{')
_HEREDOC: Final = re.compile(r"<<[-~]?(?P<end>[A-Za-z_]\w*)[ \t]*$")
_PAIRS: Final = {"{": "}", "[": "]", "(": ")"}


def one_setting_a_line(source: str) -> str:
    """The same file, with every block of several settings spread over several lines."""
    lines: list[str] = []
    until = ""
    for line in source.split("\n"):
        if until:  # the text of a heredoc belongs to somebody else
            until = "" if line.strip() == until else until
            lines.append(line)
            continue
        if found := _HEREDOC.search(line):
            until = found["end"]
        lines += _spread(line)
    return "\n".join(lines)


def _spread(line: str) -> list[str]:
    found = _ONE_LINE.match(line)
    parts = _settings(found["body"]) if found else None
    if found is None or parts is None or (len(parts) < 2 and not any(_BLOCK.match(p) for p in parts)):
        return [line]
    indent = found["indent"]
    inside = [one for part in parts for one in _spread(f"{indent}  {part}")]
    return [f"{indent}{found['head']} {{", *inside, f"{indent}}}{found['rest']}"]


def _settings(body: str) -> list[str] | None:
    """What stands between the braces, setting by setting. None when it does not end on this line."""
    parts: list[str] = []
    waiting: list[str] = []
    start = at = 0
    while at < len(body):
        char = body[at]
        if char == '"':
            if (at := _end_of_text(body, at)) < 0:
                return None
        elif char in _PAIRS:
            waiting.append(_PAIRS[char])
        elif char in "}])":
            if not waiting or waiting.pop() != char:
                return None
            if char == "}" and not waiting and _BLOCK.match(body[start:].lstrip()):
                parts.append(body[start : at + 1])  # a block ends without a comma
                start = at + 1
        elif char == "," and not waiting:
            parts.append(body[start:at])
            start = at + 1
        at += 1
    return None if waiting else [p.strip() for p in (*parts, body[start:]) if p.strip()]


def _end_of_text(body: str, start: int) -> int:
    """Where the text that begins at `start` ends. Inside `${…}` another one may begin."""
    at, depth = start + 1, 0
    while at < len(body):
        char, pair = body[at], body[at : at + 2]
        if char == "\\":
            at += 1
        elif pair in ("${", "%{"):
            depth += 1
            at += 1
        elif depth and char == "}":
            depth -= 1
        elif depth and char == '"':
            if (at := _end_of_text(body, at)) < 0:
                return -1
        elif char == '"':
            return at
        at += 1
    return -1
