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

from .folders import without_folder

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


# ─── in a whole sentence ──────────────────────────────────────────────────────

#: The name of the place, with the slips people make in it.
_HUB: Final = r"g[it]{1,2}[\s-]?h[iu]b"
#: What goes to GitHub, from "to" on: where it is sent, and under which name. It says nothing about where it comes from.
_SENT: Final = re.compile(
    rf"\b(?:push|publish|upload|commit)\w*\b(?P<a>[^\n]{{0,80}}?(?:{_HUB}|\brepo(?:sitory)?\b)[^\n,;]*)"
    rf"|\b(?:deploy|send|put|save|store|deliver)\w*\b(?:(?!\b(?:deploy|push|from)\w*\b)[^\n;]){{0,120}}?"
    rf"(?P<b>\b(?:to|into|onto)\b(?:(?!\b(?:from|on|in|is|which|that)\b)[^\n;]){{0,60}}?{_HUB}[^\n,;]*)"
    rf"|(?P<c>\b(?:create|make)\b[^\n,;]{{0,40}}\brepo[^\n,;]*)"
    rf"|(?P<d>\b{_HUB}\s+as\s+(?:an?\s+)?(?:(?:new|private|public)\s+)*repo[^\n,;]*)",
    re.I,
)
_FROM: Final = re.compile(
    rf"\b(?:from|fro|frm|form|fom|frome|fromm|frok)\s+(?:(?:my|the|our|a|private|public)\s+)*{_HUB}"
    rf"|\b(?:is|are|its|it's|lies|stands)\s+(?:\w{{1,3}}\s+){{0,2}}{_HUB}"
    rf"|\b(?:clone|fetch|get|take|pull|download|import|use)\b[^\n]{{0,80}}\b{_HUB}"
    rf"|\b(?:clone)\b|\b{_HUB}\s*(?:repo|project)|https?://github\.com/|\(\s*(?:on\s+)?{_HUB}\s*\)"
    # "github se deploy karo", "github pe hai": the owner's other language.
    rf"|\b{_HUB}\s+(?:se|wal[aei]|(?:pe|par|mein|me)\s+h(?:ai|e))\b",
    re.I,
)
#: Somebody's repository by its address, theirs or another person's.
_ADDRESS: Final = re.compile(r"github\.com[/:]([A-Za-z0-9][\w.-]*/[\w.-]*\w)", re.I)
#: "push to new repo shop-copy", "name the new repo shop-live": the name alone, without "named".
_RIGHT_BEHIND: Final = re.compile(
    r"(?:\bto\s+(?:an?\s+|my\s+|the\s+)?(?:(?:new|private|public)\s+)+repo(?:sitory)?|\bname\s+(?:the\s+|my\s+)?(?:new\s+)?repo(?:sitory)?)"
    r"\s+(?!(?:named|called|by|with|as|and|on|in|for|from|to)\b)[\"'`]?(?P<name>[A-Za-z0-9][\w.-]*\w)",
    re.I,
)
_NAMED: Final = re.compile(
    r"\b(?:named|called|by the name(?:\s+of)?|with the name(?:\s+of)?)\s+(?:as\s+)?[\"'`]?(?P<name>[A-Za-z0-9][^\"'`\n,;]*)",
    re.I,
)
#: Where a name of several words ends and the sentence goes on.
_GOES_ON: Final = re.compile(
    r"\.(?:\s|$)|\s+(?:and|then|also|with|but|plus|using|so|please|for|which|that|after|before)\b", re.I
)
#: Said in nearly every sentence about a deployment. A repository of this name is one of several that could be meant.
_IN_EVERY_SENTENCE: Final = _ABOUT_ALL | frozenset(
    "docker vercel aws amazon cloudflare pages kubernetes deploy deployment test testing demo web site website server client api "
    "new private public folder path pc computer local data backend frontend values cloud".split()
)
#: How well a part of a sentence has to fit a name, to have been meant as that name.
_SAID: Final = 0.8


#: What is left of "deploy it on my pc please" when the places are taken out of it: nothing that could be a name.
_ONLY_GRAMMAR: Final = _IN_EVERY_SENTENCE | frozenset(
    "i we you u it its it's this that these those them me us is are be am to on in at of for with and or but so as by into onto up "
    "then now again please can could would will want wants need like let lets do does dont don t s just also all everything every "
    "here there where which what how if when run runs start make put get take bring show try go going push send step steps each "
    "automatic automatically manual once more same different instead only not no yes ok okay hey hi thanks live online version "
    "container containers image computer's laptop machine real thing something first second last".split()
)


def could_name_one(sentence: str) -> bool:
    """Whether a sentence has any word that may be the name of a project. Without one nobody has to look at GitHub for it."""
    return not _ONLY_GRAMMAR.issuperset(_words(without_folder(_without_what_is_sent(sentence))))


def comes_from_github(sentence: str) -> bool:
    """Whether somebody says that their project is on GitHub, and not only that it is to be sent there."""
    return bool(_FROM.search(_without_what_is_sent(sentence)))


#: "My repo Portfolio", and not "push it to a new repo": a repository somebody has is on GitHub, also without the word.
_THEIR_REPOSITORY: Final = re.compile(r"\b(?:my|our|the)\s+(?!new\b)(?:[\w.-]+\s+){0,3}?repo(?:sitory|s)?\b", re.I)


def says_repository(sentence: str) -> bool:
    return bool(_THEIR_REPOSITORY.search(_without_what_is_sent(sentence)))


def speaks_of_github(sentence: str) -> bool:
    """Whether somebody said, in whatever words, that their project is to be looked for on GitHub. Nothing else allows it."""
    return comes_from_github(sentence) or says_repository(sentence) or bool(address_said(sentence))


def repositories_said(sentence: str, names: Sequence[str]) -> Meant:
    """Which of somebody's repositories a whole sentence is about."""
    plain = _without_what_is_sent(sentence)
    for name in names:
        if re.search(rf"(?<![\w.-]){re.escape(name)}(?:\.git)?(?![\w-])", plain, re.I):
            return Meant(name, (name,))
    words = _words(without_folder(plain))
    parts = [words[at : at + size] for size in range(1, 6) for at in range(len(words) - size + 1)]
    parts = [part for part in parts if not _IN_EVERY_SENTENCE.issuperset(part)]
    best = {name: max((_fits(part, _words(_short(name))) for part in parts), default=0.0) for name in names}
    sure = [set(_words(_short(name))) for name in names if best[name] >= _SAID]
    # "Testing on portfolio" says the word "portfolio" too, and means the longer name.
    near = (n for n in names if best[n] >= 0.5 and not any(set(_words(_short(n))) < other for other in sure))
    ranked = sorted(near, key=lambda name: -best[name])
    if not ranked:
        return Meant()
    first = best[ranked[0]]
    certain = first >= _SAID and (len(ranked) == 1 or best[ranked[1]] <= first - _NEAR)
    return Meant(ranked[0] if certain else "", tuple(ranked[:6]))


def new_repository_said(sentence: str) -> str:
    """The name somebody wants for the repository their project is sent to, the way GitHub writes it. Empty when they gave none."""
    for line in reversed(sentence.split("\n")):  # what they said last puts right what they said before
        for sent in _SENT.finditer(line):
            if found := _NAMED.search(sent.group(0)):
                return repository_slug(_GOES_ON.split(found["name"], maxsplit=1)[0])
        if behind := _RIGHT_BEHIND.search(line):
            return repository_slug(behind["name"])
    return ""


def goes_to_github(sentence: str) -> bool:
    """Whether they want it sent to GitHub. Its name alone, or an address, may only say where the project is."""
    return bool(_SENT.search(sentence) or _RIGHT_BEHIND.search(sentence)) or (
        re.search(_HUB, sentence, re.I) is not None and not comes_from_github(sentence)
    )


def address_said(sentence: str) -> str:
    """`owner/name` of an address on GitHub in the sentence."""
    found = _ADDRESS.search(sentence)
    return found.group(1).removesuffix(".git") if found else ""


def repository_slug(name: str) -> str:
    """A name as GitHub keeps it. It makes a hyphen of everything else, and whoever looks for the name has to know that."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-")[:100]


def _without_what_is_sent(sentence: str) -> str:
    def rest(found: re.Match[str]) -> str:
        sent = next(part for part in found.groups() if part is not None)
        return found.group(0).removesuffix(sent) + " "

    return _SENT.sub(rest, sentence)


def _short(name: str) -> str:
    return name.rpartition("/")[2]


#: "portfolioproject" is the project portfolio.
_WRITTEN_TOGETHER: Final = re.compile(r"^([a-z0-9]{4,}?)(project|repository|repo|website)$")


def _words(name: str) -> list[str]:
    parted = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    words = [word.lower() for word in re.split(r"[^A-Za-z0-9]+", parted) if word]
    return [part for word in words for part in _WRITTEN_TOGETHER.sub(r"\1 \2", word).split()]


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


__all__ = [
    "Meant",
    "address_said",
    "comes_from_github",
    "could_name_one",
    "goes_to_github",
    "new_repository_said",
    "repositories_said",
    "repository_meant",
    "repository_slug",
]
