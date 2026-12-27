# SPDX-License-Identifier: Apache-2.0
"""Which of somebody's repositories they mean, from the words they use for it.

"The code review platform project" is `me/Code_review_platform`. A model wrote the words down as if they were the name, and a
guess of its own would have been no better: only the list on GitHub says what there is.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Final

#: Said about every repository, so it tells none of them apart. One that is really called so is still found.
_ABOUT_ALL: Final = frozenset(
    {"project", "projects", "repo", "repos", "repository", "github", "git", "the", "a", "an", "my", "our", "from", "app", "application",
     "code", "called", "named", "one"}
)  # fmt: skip
#: From here on it is that one, when no other comes near.
_SURE: Final = 0.6
_NEAR: Final = 0.2
_POSSIBLE: Final = 0.3
#: How alike two whole names have to be, letter by letter.
_WHOLE: Final = 0.86


@dataclass(frozen=True, slots=True)
class Meant:
    #: The one they mean, when that is certain. Otherwise empty: a wrong one is worse than a question.
    one: str = ""
    #: What it could be, the best first.
    possible: tuple[str, ...] = ()


def repository_meant(said: str, names: Sequence[str]) -> Meant:
    """`names` are `owner/name`, as the list on GitHub has them, the one that was worked on last first."""
    plain = re.sub(r"^https?://github\.com/|\.git$|/$", "", said.strip()).lower()
    exact = [name for name in names if plain in (name.lower(), _short(name).lower())]
    if exact:
        return Meant(exact[0], tuple(exact)) if len(exact) == 1 or "/" in plain else Meant(possible=tuple(exact))
    words = _words(plain.rpartition("/")[2])
    scored = [(score, name) for name in names if (score := _fits(words, _words(_short(name)))) >= _POSSIBLE]
    scored.sort(key=lambda one: -one[0])  # stable, so the newest stays first among equals
    if not scored:
        return Meant()
    possible = tuple(name for _, name in scored[:6])
    certain = scored[0][0] >= _SURE and (len(scored) == 1 or scored[1][0] <= scored[0][0] - _NEAR)
    return Meant(possible[0] if certain else "", possible)


def _short(name: str) -> str:
    return name.rpartition("/")[2]


def _words(name: str) -> list[str]:
    parted = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return [word.lower() for word in re.split(r"[^A-Za-z0-9]+", parted) if word]


def _fits(said: Sequence[str], own: Sequence[str]) -> float:
    """1 when both are the same words, less for every word that only one of them has."""
    telling = [word for word in said if word not in _ABOUT_ALL or word in own]
    if not telling or not own:
        return 0.0
    # Written together, or with a slip in it: "zkvalt" for `Zk-Vault`.
    whole = SequenceMatcher(None, "".join(telling), "".join(own)).ratio()
    found = sum(any(_alike(one, other) for other in telling) for one in own) / len(own)
    used = sum(any(_alike(one, other) for other in own) for one in telling) / len(telling)
    return max(found * used, whole if whole >= _WHOLE and len("".join(own)) >= 5 else 0.0)


def _alike(one: str, other: str) -> bool:
    """The same word, or a slip of the fingers in a longer one."""
    return one == other or (min(len(one), len(other)) >= 4 and SequenceMatcher(None, one, other).ratio() >= 0.8)


__all__ = ["Meant", "repository_meant"]
