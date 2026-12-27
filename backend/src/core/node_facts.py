# SPDX-License-Identifier: Apache-2.0
"""Two things about a Node project that decide whether its image can be built, and that can be read from its files.

A lock file that does not have what `package.json` asks for stops `npm ci` after half a minute. A Next.js project makes the
folder `.next/standalone` only when its configuration says so, and an image that copies it otherwise fails at its last step.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Collection, Mapping
from typing import Any, Final

_NEXT_CONFIG: Final = re.compile(r"(?:^|/)next\.config\.(?:[cm]?js|[cm]?ts)$")
_STANDALONE: Final = re.compile(r"""\boutput\s*:\s*["'`]standalone["'`]|\boutput["']?\s*:[^\n,]*standalone""")


def locked_names(lock: str) -> frozenset[str]:
    """What a `package-lock.json` has at the top of `node_modules`. Empty when it cannot be read."""
    held = _document(lock)
    packages = _mapping(held.get("packages"))
    if packages:
        return frozenset(p.removeprefix("node_modules/") for p in packages if p.startswith("node_modules/"))
    return frozenset(_mapping(held.get("dependencies")))  # the format of npm 6


def not_in_the_lock(package: str, there: frozenset[str]) -> list[str]:
    """What `package.json` asks for and its lock file does not have. Empty when that cannot be said for certain."""
    asked = _document(package)
    wanted = {
        str(name): str(version)
        for group in ("dependencies", "devDependencies", "optionalDependencies")
        for name, version in _mapping(asked.get(group)).items()
    }
    if not there:
        return []
    return sorted(
        name
        for name, version in wanted.items()
        # What comes from a folder, a link or a workspace is written down in other ways.
        if name not in there and not re.match(r"(?:file|link|workspace|portal):|\*$|\.", version)
    )


def lock_beside(package_path: str) -> str:
    return posixpath.join(posixpath.dirname(package_path), "package-lock.json")


def next_configs(bodies: Mapping[str, str]) -> dict[str, bool]:
    """Every Next.js configuration, with whether it makes a standalone server."""
    return {path: bool(_STANDALONE.search(body)) for path, body in bodies.items() if _NEXT_CONFIG.search(path)}


def above_every_prompt(
    bodies: Mapping[str, str], locks: Mapping[str, frozenset[str]], *, written: Collection[str] = ()
) -> str:
    """What is true of this project whatever anybody plans, for those who write a prompt or a file. Empty when nothing is.

    A prompt once asked for `npm ci` and `.next/standalone`, and the check of the files then refused both. A strong model
    sees which of the two is right. A small one did what the prompt said, three times. `written` are the files being
    written now, which may change what a fact is about.
    """
    said = []
    for path in sorted(p for p in bodies if posixpath.basename(p) == "package.json" and p not in written):
        lock = lock_beside(path)
        if lock not in written and (absent := not_in_the_lock(bodies[path], locks.get(lock, frozenset()))):
            named = f"{', '.join(absent[:6])}{' and others' if len(absent) > 6 else ''}"
            said.append(
                f"- `{lock}` is out of date: it does not have {named}. `npm ci` stops there every time. Install with `npm install`."
            )
    for path, standalone in sorted(next_configs(bodies).items()):
        if not standalone and path not in written:
            said.append(
                f"- `{path}` does not say `output: 'standalone'`, so there is no `.next/standalone` and no `server.js`. The last stage "
                "gets `.next`, `node_modules`, `package.json` and, when the project has one, `public`, and it starts with `npm start`."
            )
    if not said:
        return ""
    return (
        "# WHAT IS TRUE OF THIS PROJECT\n\nRead from its files. It counts more than anything a prompt or a plan says, and a file that "
        "goes against it is refused:\n" + "\n".join(said)
    )


def _document(body: str) -> Mapping[str, Any]:
    try:
        return _mapping(json.loads(body))
    except ValueError:
        return {}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
