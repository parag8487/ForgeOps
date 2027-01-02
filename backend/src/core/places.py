# SPDX-License-Identifier: Apache-2.0
"""Where a project can go. The one list that the questions, the chat, the checks, the order and the pages all read.

Each of them once had a table of its own, and they came to disagree: the user said four places, the question offered two of
them, and the step went to a fifth.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from .repository_names import goes_to_github

#: What makes a word part of a refusal: "not to Vercel", "instead of AWS".
_NOT: Final = re.compile(
    r"(?:\bnot?\b|\bnever\b|\b(?:do|does|did|is|are|ca|wo|should|would)n['’]?t\b|\bwithout\b|\binstead of\b|\brather than\b|\bexcept\b|\bno longer\b)[^.,;\n]{0,24}$",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Place:
    id: str
    #: In a sentence: "Deploy it to …".
    name: str
    #: As an option to choose, and what choosing it means.
    label: str
    detail: str
    #: The kinds of delivery step that go there.
    kinds: frozenset[str]
    #: How it is recognised in what somebody says, as a place to go to.
    said: re.Pattern[str]
    #: How an option of a question is recognised as this place.
    option: re.Pattern[str]
    #: The account that has to be connected, by the name ForgeOps uses.
    account: str = ""
    #: Only finished files can be there, so nothing that needs a server of its own.
    only_files: bool = False
    #: Kinds that can go there too, although they can go elsewhere as well.
    also: frozenset[str] = frozenset()


#: In the order in which they are delivered. The user's own computer shows what does not build, for nothing and before
#: anything goes out. GitHub is next to last, so that it gets what works. A cloud waits for a yes to its costs.
PLACES: Final[tuple[Place, ...]] = (
    Place(
        "computer",
        "this computer, with Docker",
        "Your own computer, in Docker",
        "ForgeOps builds the containers and starts them here by itself. It costs nothing, it runs while this computer and Docker do, and it "
        "shows first whether everything builds.",
        frozenset({"docker", "compose"}),
        re.compile(
            r"\b(?:my|this|own|the user's|local)\s+(?:own\s+)?(?:computer|machine|laptop|pc)\b|\blocal(?:ly|host)?\b|\bdocker\b|\bhere\s+with\s+docker\b",
            re.I,
        ),
        re.compile(
            r"\b(?:your|my|own|this|the user's|local)\s+(?:own\s+)?(?:computer|machine|laptop|pc)\b|\blocal(?:ly|host)?\b",
            re.I,
        ),
    ),
    Place(
        "vercel",
        "Vercel",
        "Vercel",
        "Vercel builds the site from its source and gives it an address with HTTPS. Good for Next.js and other web front ends, with functions "
        "for the server's part. There is a free plan for personal projects.",
        frozenset({"vercel"}),
        re.compile(r"\bvercel\b", re.I),
        re.compile(r"\bvercel\b", re.I),
        "vercel",
    ),
    Place(
        "cloudflare",
        "Cloudflare Pages",
        "Cloudflare Pages",
        "The finished files of a website, served from Cloudflare's network, for nothing in most cases. It runs no server, so a project that "
        "needs one cannot go there.",
        frozenset({"cloudflare"}),
        re.compile(r"\bcloud\s?flare\b", re.I),
        re.compile(r"\bcloud\s?flare\b", re.I),
        "cloudflare",
        only_files=True,
    ),
    Place(
        "github",
        "GitHub",
        "A GitHub repository",
        "The project with its deployment files, in a repository of yours, new or existing, private or public.",
        frozenset({"github"}),
        # "Get it from GitHub" is where it comes from, and not where it goes.
        re.compile(
            r"\b(?:push|publish|upload|commit|put|send|deploy|release)\b(?:(?!\bfrom\b)[^.\n]){0,80}\bgit\s?hub\b|\bto\s+(?:my\s+|a\s+)?git\s?hub\b",
            re.I,
        ),
        re.compile(r"\bgit\s?hub\b", re.I),
        "github",
    ),
    Place(
        "kubernetes",
        "the Kubernetes cluster",
        "A Kubernetes cluster",
        "For a cluster you have already. ForgeOps applies the manifests or the chart and follows the rollout.",
        frozenset({"kubernetes", "helm"}),
        re.compile(r"\bkubernetes\b|\bk8s\b|\bcluster\b", re.I),
        re.compile(r"\bkubernetes\b|\bk8s\b", re.I),
    ),
    Place(
        "aws",
        "AWS",
        "A large cloud: AWS, Google Cloud or Azure",
        "I choose the service that fits this project and write what creates it. You need an account there, and it costs money: you see the "
        "price and say yes before anything is made.",
        frozenset({"opentofu"}),
        re.compile(r"\baws\b|\bamazon(?:\s+web\s+services)?\b", re.I),
        re.compile(r"\b(?:AWS|Amazon|Google Cloud|GCP|Azure)\b"),
        "aws",
        # A cluster at Amazon is a cluster, and at Google or Azure some things are done by hand.
        also=frozenset({"kubernetes", "helm", "manual"}),
    ),
)
BY_ID: Final[Mapping[str, Place]] = {place.id: place for place in PLACES}
#: What people also call them.
_SAME: Final[Mapping[str, str]] = {
    "this computer": "computer",
    "my computer": "computer",
    "my pc": "computer",
    "pc": "computer",
    "local": "computer",
    "locally": "computer",
    "docker": "computer",
    "localhost": "computer",
    "the user's computer": "computer",
    "cloudflare pages": "cloudflare",
    "cloud flare": "cloudflare",
    "amazon": "aws",
    "cluster": "kubernetes",
    "k8s": "kubernetes",
}


def places_named(words: str) -> tuple[list[str], list[str]]:
    """A list such as "vercel, this computer" as ids in the order of delivery, and what of it is no place."""
    found: set[str] = set()
    unknown: list[str] = []
    for one in re.split(r"\s*(?:,|;|\band\b|\+|&)\s*", words.strip().lower()):
        name = _SAME.get(one, one).removeprefix("the ")
        if name in BY_ID:
            found.add(name)
        elif one:
            unknown.append(one)
    return in_order(found), unknown


#: "In my pc in this folder C:\\work" says where the project lies. It is no wish to run it there.
_LIES: Final = re.compile(
    r"(?<!run )(?<!run it )(?<!start it )(?<!host it )\b(?:(?:is|lies|saved|stored|also)\s+)?(?:on|in|from|at|to)?\s*"
    r"\b(?:my|this|the|our|own)\s+(?:own\s+)?(?:computer|machine|laptop|pc)\b"
    r"(?=[^.;,\n]{0,40}?(?:\bfolder\b|\bpath\b|\bdirectory\b|\b[A-Za-z]:[\\/]))",
    re.I,
)
_AT_THE_PATH: Final = re.compile(
    r"(?:\bfolder\b|\bpath\b|\bdirectory\b)[^.;,\n]{0,20}?\b(?:on|in|of)\s+(?:my|this|the)\s+(?:own\s+)?(?:computer|machine|laptop|pc)\b",
    re.I,
)


def _without_where_it_lies(sentence: str) -> str:
    return _AT_THE_PATH.sub(" ", _LIES.sub(" ", sentence))


def speaks_of_this_computer(sentence: str) -> bool:
    """Whether it is to run here, in whatever words. A folder on it does not count."""
    plain = _without_where_it_lies(sentence)
    return bool(
        re.search(r"\b(?:docker|container\w*|local(?:ly|host)?|laptop|machine|computer|pc|here)\b", plain, re.I)
    )


def places_said(sentence: str) -> list[str]:
    """The places somebody wants their project to go to, from their own words, in the order of delivery."""
    found = set()
    sentence = _without_where_it_lies(sentence)
    for place in PLACES:
        # The last word about a place counts: "to AWS and Vercel", and then "no, not AWS".
        mentions = list(place.said.finditer(sentence))
        if mentions and not _NOT.search(sentence[: mentions[-1].start()]):
            found.add(place.id)
    # "From my GitHub" and an address there say where the project is, and not that it is to be sent there.
    if "github" in found and not goes_to_github(sentence):
        found.discard("github")
    # "A Docker image on AWS" goes to AWS. The word alone means this computer only when nothing else is named with it.
    if "computer" in found and found & {"aws", "kubernetes"} and not _here(sentence):
        found.discard("computer")
    return in_order(found)


#: "On my docker and on AWS" names two places, and "a Docker image on AWS" one.
_ON_DOCKER: Final = re.compile(
    r"\b(?:on|to|in|into)\s+(?:my\s+)?(?:own\s+)?docker\b(?!\s+(?:image|hub))|\bmy\s+docker\b", re.I
)


def _here(sentence: str) -> bool:
    if any(not _NOT.search(sentence[: match.start()]) for match in _ON_DOCKER.finditer(sentence)):
        return True
    return any(
        match.group(0).lower() != "docker" and not _NOT.search(sentence[: match.start()])
        for match in BY_ID["computer"].said.finditer(sentence)
    )


def in_order(ids: Iterable[str]) -> list[str]:
    wanted = set(ids)
    return [place.id for place in PLACES if place.id in wanted]


def place_of(kind: str) -> Place | None:
    """Where a kind of step goes."""
    return next((place for place in PLACES if kind in place.kinds), None)


def place_of_option(label: str) -> Place | None:
    """The place an option of a question stands for. One that names several is none of them."""
    found = [place for place in PLACES if place.option.search(label)]
    return found[0] if len(found) == 1 else None


def delivered_in_order[T: Any](steps: Sequence[T]) -> list[T]:
    """The steps of a plan, the user's own computer first. Steps for one place keep the order they were planned in."""
    ranks = {place.id: rank for rank, place in enumerate(PLACES)}

    def rank(step: Any) -> int:
        kind = step["kind"] if isinstance(step, Mapping) else step.kind
        place = place_of(str(kind))
        return ranks[place.id] if place is not None else len(ranks)

    return sorted(steps, key=rank)


def missing_places(wanted: Iterable[str], kinds: Collection[str]) -> list[Place]:
    """The places that were chosen and that no step goes to."""
    return [BY_ID[one] for one in in_order(wanted) if not (BY_ID[one].kinds | BY_ID[one].also) & set(kinds)]


def in_words(ids: Iterable[str]) -> str:
    names = [BY_ID[one].name for one in in_order(ids)]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}" if names else ""


__all__ = [
    "BY_ID",
    "PLACES",
    "Place",
    "delivered_in_order",
    "in_order",
    "in_words",
    "missing_places",
    "place_of",
    "place_of_option",
    "places_named",
    "places_said",
]
