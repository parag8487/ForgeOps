# SPDX-License-Identifier: Apache-2.0
"""Two things about a Node project that decide whether its image can be built, and that can be read from its files.

A lock file that does not have what `package.json` asks for stops `npm ci` after half a minute. A Next.js project makes the
folder `.next/standalone` only when its configuration says so, and an image that copies it otherwise fails at its last step.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Mapping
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


def _document(body: str) -> Mapping[str, Any]:
    try:
        return _mapping(json.loads(body))
    except ValueError:
        return {}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
